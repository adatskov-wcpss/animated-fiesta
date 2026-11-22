"""
Selkies Forge engine - desktop image auto-update

Keeps every desktop on the newest Selkies image of its kind, with the forge
layer (screen guard, Cam & Mic passthrough, first-run fixes) put back on top.

Every few hours (FORGE_IMAGE_UPDATE_EVERY, default 6 h) the images that the
forge's desktops run on are pulled again; a pull only fetches what changed.
A desktop is "behind" when it does not run the layer tag the newest base plus
this forge's layer would give, so a new forge layer moves desktops along too.

A desktop behind is recreated on the new image (lifecycle "refresh": same
ports, environment, /config volume, alpha features, tunnel; files survive):
  * stopped desktops at once, and they stay stopped;
  * running ones only once nobody has watched them for
    FORGE_IMAGE_UPDATE_IDLE seconds (default 30 min), so nobody is cut off;
  * never while a job (launch, repair) holds the desktop's lock.
A desktop held on its Selkies version (lifecycle hold_updates) keeps its
base image but still gets a new forge layer on it, so forge fixes reach it.
Pulled desktop images only: a built recipe updates when it is rebuilt, and
Kasm desktops are not Selkies. Turn it off in the web UI or with
FORGE_IMAGE_AUTO_UPDATE=0.
"""

import os
import threading
import time

from . import catalog, events, layer
from .host import host_info, image_id, image_present
from .images import do_pull, layer_repo
from .jobs import Job, job_put
from .paths import STATE
from .scheduler import slot
from .util import jload, jsave, run

STATE_JSON = os.path.join(STATE, "image-updates.json")
EVERY = int(os.environ.get("FORGE_IMAGE_UPDATE_EVERY") or 6 * 3600)
IDLE_S = int(os.environ.get("FORGE_IMAGE_UPDATE_IDLE") or 1800)
APPLY_EVERY = 300
_lock = threading.Lock()


def enabled():
    if os.environ.get("FORGE_IMAGE_AUTO_UPDATE", "1") == "0":
        return False
    return jload(STATE_JSON, {}).get("auto", True) is not False


def set_enabled(on):
    with _lock:
        st = jload(STATE_JSON, {})
        st["auto"] = bool(on)
        jsave(STATE_JSON, st)
    return report()


def _updatable(inst):
    """The catalog entry of a desktop this can update, or None."""
    entry = catalog.BY_ID.get((inst.get("entry") or {}).get("id") or "")
    if not entry or entry.get("kind") != "pull" or entry.get("profile") == "kasm":
        return None
    return entry


def wanted_image(entry):
    """The layer tag a desktop of `entry` should run, or None while its base is missing."""
    base = entry["image"]
    bid = image_id(base)
    if not bid:
        return None
    return "%s:%s" % (layer_repo(entry), layer.digest(bid, None))


def behind(instances=None):
    """[(instance, entry, wanted tag, base)] for every desktop not on the image it should run.

    Normally that is the newest base plus this forge's layer (base None). A desktop held on its Selkies
    version keeps its base (the image its layer says it was built on) and only gets the newest forge layer
    on it; a held desktop whose layer predates that label is left as it is.
    """
    from .registry import docker_instances
    out = []
    for inst in (docker_instances() if instances is None else instances):
        entry = _updatable(inst)
        if not entry:
            continue
        if inst.get("hold_updates"):
            bid = inst.get("base_id")
            if not bid or not image_present(bid):
                continue
            want, base = "%s:%s" % (layer_repo(entry), layer.digest(bid, None)), bid
        else:
            want, base = wanted_image(entry), None
        if want and inst.get("image") != want:
            out.append((inst, entry, want, base))
    return out


def pull_latest(job=None, instances=None):
    """Pull the base image of every kind of desktop in use. {image: changed?}."""
    from .registry import docker_instances
    insts = docker_instances() if instances is None else instances
    images = sorted({e["image"] for e in (_updatable(i) for i in insts) if e and image_present(e["image"])})
    job = job or Job("image-update", None, "Desktop image update")
    arch = host_info().get("arch")
    changed = {}
    for img in images:
        before = image_id(img)
        try:
            with slot("pull", job):
                job.log("pull     : %s" % img)
                do_pull(img, arch, job)
        except Exception as ex:
            job.log("pull failed for %s: %s" % (img, str(ex)[:300]), "err")
            changed[img] = False
            continue
        after = image_id(img)
        changed[img] = bool(after and after != before)
        if changed[img] and before:
            with _lock:
                st = jload(STATE_JSON, {})
                st["old_ids"] = sorted(set(st.get("old_ids") or []) | {before})
                jsave(STATE_JSON, st)
        if changed[img]:
            events.record("forge", "image-updated", "%s has a newer version" % img)
            job.log("newer    : %s" % img)
        else:
            job.log("current  : %s" % img)
    return changed


def apply(now=None, instances=None, idle_s=IDLE_S):
    """Move every desktop that may be moved onto the newest image + layer. Returns what happened."""
    from .lifecycle import reconfigure
    from .watchdog import session_health
    done, waiting, failed, moved_to = [], [], [], {}
    for inst, entry, want, base in behind(instances):
        name = inst["name"]
        if inst.get("running"):
            h = session_health(name) or {}
            if h.get("viewers") or h.get("idle_s") is None or int(h.get("idle_s") or 0) < idle_s:
                waiting.append(name)
                continue
        try:
            if base:
                reconfigure(name, base=base)       # held: newest forge layer on the Selkies it has
            else:
                reconfigure(name, refresh=True)
            events.record(name, "image-refreshed", "moved to %s" % want)
            done.append(name)
            moved_to[layer_repo(entry)] = want
        except Exception as ex:
            failed.append({"name": name, "error": str(ex)[:300]})
    if done:
        _tidy_old_bases(moved_to)
    with _lock:
        st = jload(STATE_JSON, {})
        st.update(applied_at=time.time(), waiting=waiting,
                  last_moved=done or st.get("last_moved") or [], failed=failed)
        jsave(STATE_JSON, st)
    return {"moved": done, "waiting": waiting, "failed": failed}


def _tidy_old_bases(moved_to=None):
    """Remove the old layers and the base images this replaced, once nothing runs on them
    (docker refuses to remove an image a container uses)."""
    for repo, want in (moved_to or {}).items():
        rc, out, _ = run(["docker", "images", repo, "--format", "{{.Repository}}:{{.Tag}}"], timeout=30)
        for tag in out.split():
            if tag != want:
                run(["docker", "rmi", tag], timeout=120)
    with _lock:
        st = jload(STATE_JSON, {})
        left = []
        for iid in st.get("old_ids") or []:
            rc, _out, err = run(["docker", "rmi", iid], timeout=120)
            if rc != 0 and "no such image" not in (err or "").lower():
                left.append(iid)
        st["old_ids"] = left
        jsave(STATE_JSON, st)


def check_now(job=None):
    """Pull, then move whatever may move now; the rest follows when idle."""
    job = job or Job("image-update", None, "Desktop image update")
    try:
        job.set_phase("fetch", "Checking for newer desktop images", 0.05)
        changed = pull_latest(job)
        job.set_phase("apply", "Moving desktops onto the new images", 0.85)
        res = apply()
        with _lock:
            st = jload(STATE_JSON, {})
            st.update(checked_at=time.time(), changed=[k for k, v in changed.items() if v],
                      error=None)
            jsave(STATE_JSON, st)
        res["changed"] = changed
        job.finish(res)
        return res
    except Exception as ex:
        with _lock:
            st = jload(STATE_JSON, {})
            st.update(checked_at=time.time(), error=str(ex)[:300])
            jsave(STATE_JSON, st)
        job.fail(str(ex)[:500])
        raise


def report():
    st = jload(STATE_JSON, {})
    try:
        pending = [b[0]["name"] for b in behind()]
    except Exception:
        pending = []
    return {"auto": enabled(), "every_s": EVERY, "idle_s": IDLE_S,
            "checked_at": st.get("checked_at"), "applied_at": st.get("applied_at"),
            "changed": st.get("changed") or [], "pending": pending,
            "waiting": st.get("waiting") or [], "failed": st.get("failed") or [],
            "error": st.get("error")}


def _loop():
    time.sleep(120)
    last_check = float(jload(STATE_JSON, {}).get("checked_at") or 0)
    while True:
        try:
            if enabled():
                if time.time() - last_check >= EVERY:
                    last_check = time.time()
                    check_now(job_put(Job("image-update", None, "Desktop image update")))
                else:
                    apply()
        except Exception:
            pass
        time.sleep(APPLY_EVERY)


def start():
    threading.Thread(target=_loop, daemon=True, name="image-updates").start()
