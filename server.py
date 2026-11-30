"""
Single-hit API: one POST request runs the whole pipeline (strategy pick -> quote/
carousel -> reel/caption -> Instagram publish) and returns the result. A separate
/analyze endpoint refreshes performance metrics on past posts and nudges the growth
strategy's weights toward whatever's actually working.

Run:
    uvicorn server:app --host 0.0.0.0 --port 8000

Post content (reel or carousel, picked by the current growth strategy). Some
platforms (Railway included) enforce a hard ceiling of roughly 15s on synchronous
request handling, far shorter than this pipeline actually takes (Groq calls + audio
download + ffmpeg + Instagram login/upload = 30-90s+), so this returns immediately
with a job_id and does the real work in a background thread:
    curl -X POST http://localhost:8000/post-reel -H "x-api-key: $API_TRIGGER_KEY"
    curl http://localhost:8000/jobs/<job_id> -H "x-api-key: $API_TRIGGER_KEY"

Dry run (builds the content, skips the actual Instagram upload):
    curl -X POST "http://localhost:8000/post-reel?dry_run=true" -H "x-api-key: $API_TRIGGER_KEY"

Force a content type instead of letting the strategy pick:
    curl -X POST "http://localhost:8000/post-reel?content_type=carousel" -H "x-api-key: $API_TRIGGER_KEY"

Refresh metrics on past posts and adjust the strategy (run this on a slower cron,
e.g. weekly, so there's actually new engagement data to learn from) — also
backgrounded for the same reason:
    curl -X POST http://localhost:8000/analyze -H "x-api-key: $API_TRIGGER_KEY"
    curl http://localhost:8000/jobs/<job_id> -H "x-api-key: $API_TRIGGER_KEY"

Inspect current strategy weights / recent post log (read-only):
    curl http://localhost:8000/strategy -H "x-api-key: $API_TRIGGER_KEY"
    curl http://localhost:8000/content-log -H "x-api-key: $API_TRIGGER_KEY"

This deployment assumes NO persistent volume: the session, content log and strategy
files all die with the container, and everything is recovered through the API instead.

Instagram session. A cold password login from a datacenter IP on an unrecognized
device gets challenged for an emailed code that a server can't answer, so the session
has to be established somewhere interactive and handed over. Set INSTAGRAM_SESSION_JSON
(raw JSON or base64) to survive redeploys, or push one into a running container:
    curl -X POST http://localhost:8000/session/upload -H "x-api-key: $API_TRIGGER_KEY" \
      -H "Content-Type: application/json" -d @.ig_session/instagrapi_settings.json
    curl http://localhost:8000/session/status -H "x-api-key: $API_TRIGGER_KEY"
    curl http://localhost:8000/session/export -H "x-api-key: $API_TRIGGER_KEY"

Content log / strategy. Rebuilt from the account's real posts — a pipeline run does
this automatically when the log is empty, or force it:
    curl -X POST http://localhost:8000/state/rebuild -H "x-api-key: $API_TRIGGER_KEY"

A rebuild cannot recover the quotes, though (they live in the image, not the caption),
and the quote dedupe reads them. So a post published from somewhere else — a laptop
run — has to hand its log over, or this deployment may repeat that quote:
    curl -X POST http://localhost:8000/content-log/upload -H "x-api-key: $API_TRIGGER_KEY" \
      -H "Content-Type: application/json" -d @assets/content_log.json
"""
import base64
import json
import os
from typing import Optional

from dotenv import load_dotenv
from fastapi import Body, FastAPI, Header, HTTPException

from pipeline.run import run_pipeline
from pipeline import ig_client, analytics, strategy, content_log, jobs
from pipeline.paths import getenv_clean

load_dotenv()

app = FastAPI(title="Philosopher Reel Bot")

API_TRIGGER_KEY = getenv_clean("API_TRIGGER_KEY")


def _check_key(x_api_key: str | None):
    if API_TRIGGER_KEY and x_api_key != API_TRIGGER_KEY:
        raise HTTPException(status_code=401, detail="Missing or invalid x-api-key header")


@app.post("/post-reel")
def post_reel(
    dry_run: bool = False,
    content_type: Optional[str] = None,
    x_api_key: str | None = Header(default=None),
):
    _check_key(x_api_key)
    if content_type and content_type not in ("reel", "carousel"):
        raise HTTPException(status_code=400, detail="content_type must be 'reel' or 'carousel'")

    job_id = jobs.run_in_background("post-reel", run_pipeline, dry_run=dry_run, content_type=content_type)
    return {"status": "started", "job_id": job_id}


@app.post("/analyze")
def analyze(x_api_key: str | None = Header(default=None)):
    """Refresh metrics on past posts and nudge the strategy weights from them."""
    _check_key(x_api_key)

    username = getenv_clean("INSTAGRAM_USERNAME")
    password = getenv_clean("INSTAGRAM_PASSWORD")
    if not username or not password:
        raise HTTPException(status_code=500, detail="INSTAGRAM_USERNAME / INSTAGRAM_PASSWORD missing from .env")

    def _analyze():
        cl = ig_client.get_client(username, password)
        content_log.hydrate_if_empty(cl)
        return analytics.run_analysis_cycle(cl)

    job_id = jobs.run_in_background("analyze", _analyze)
    return {"status": "started", "job_id": job_id}


@app.get("/jobs/{job_id}")
def get_job(job_id: str, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    job = jobs.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    return job


@app.get("/strategy")
def get_strategy(x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    return strategy.load_strategy()


@app.get("/content-log")
def get_content_log(limit: int = 50, x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    records = content_log.load_log()
    return {"total": len(records), "records": records[-limit:]}


@app.post("/session/upload")
def upload_session(session: dict = Body(...), x_api_key: str | None = Header(default=None)):
    """
    Seed this deployment's Instagram login session from an already-trusted one
    (e.g. dumped locally via instagrapi's Client.dump_settings). A fresh login from
    a datacenter IP with no prior session gets scrutinized far more heavily by
    Instagram's anti-bot systems than reusing an established session — this avoids
    that entirely. Without a persistent volume at DATA_DIR, this only lasts until
    the next redeploy/restart.
    """
    _check_key(x_api_key)
    ig_client.SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    ig_client.SESSION_FILE.write_text(json.dumps(session), encoding="utf-8")
    return {"status": "ok", "path": str(ig_client.SESSION_FILE), "bytes_written": len(json.dumps(session))}


@app.post("/content-log/upload")
def upload_content_log(
    payload: list | dict = Body(...),
    x_api_key: str | None = Header(default=None),
):
    """
    Seed this deployment's content log from one kept elsewhere — the counterpart to
    /session/upload, and the only way a quote posted from another machine reaches the
    dedupe here.

    /state/rebuild recovers a post's id, date, type and metrics from the Instagram API,
    but never its quote: the quote is rendered into the image, so the API has no copy.
    A post published from a laptop is therefore a post this deployment could repeat.

    Takes a bare list of records or {"records": [...]}, and merges rather than
    replaces (see content_log.merge_incoming), so an older upload can't undo newer
    state here:
        curl -X POST http://localhost:8000/content-log/upload -H "x-api-key: $API_TRIGGER_KEY" \
          -H "Content-Type: application/json" -d @assets/content_log.json
    """
    _check_key(x_api_key)
    records = payload.get("records") if isinstance(payload, dict) else payload
    if not isinstance(records, list):
        raise HTTPException(
            status_code=400,
            detail="body must be a list of log records, or an object with a 'records' list",
        )
    if not all(isinstance(r, dict) for r in records):
        raise HTTPException(status_code=400, detail="every log record must be an object")
    return {"status": "ok", **content_log.merge_incoming(records)}


@app.get("/session/status")
def session_status(x_api_key: str | None = Header(default=None)):
    _check_key(x_api_key)
    exists = ig_client.SESSION_FILE.exists()
    return {
        "exists": exists,
        "path": str(ig_client.SESSION_FILE),
        "size_bytes": ig_client.SESSION_FILE.stat().st_size if exists else None,
    }


@app.get("/session/export")
def export_session(x_api_key: str | None = Header(default=None)):
    """
    Dump the live session so it can be pasted into the INSTAGRAM_SESSION_JSON env var.
    A session refreshed by a successful login only lives as long as this container, so
    exporting it after a healthy run is what makes the next redeploy cold-start-free.

    Returns real login credentials — treat the response like the account password.
    """
    _check_key(x_api_key)
    settings = ig_client.export_settings()
    if settings is None:
        raise HTTPException(status_code=404, detail="no session on disk yet")
    raw = json.dumps(settings)
    return {
        "settings": settings,
        "base64": base64.b64encode(raw.encode()).decode(),
        "bytes": len(raw),
    }


@app.post("/state/rebuild")
def rebuild_state(limit: int = 100, x_api_key: str | None = Header(default=None)):
    """
    Rebuild the content log from the account's real Instagram posts, then re-derive the
    strategy weights from it. This is the recovery path for running without a persistent
    volume: the log and strategy files die with each container, but the posts don't.

    Post count, media ids, timestamps, content types and metrics come back exactly; the
    author is only matched heuristically from the caption and the quote not at all, so a
    rebuilt log is thinner than one accumulated live.
    """
    _check_key(x_api_key)

    username = getenv_clean("INSTAGRAM_USERNAME")
    password = getenv_clean("INSTAGRAM_PASSWORD")
    if not username or not password:
        raise HTTPException(status_code=500, detail="INSTAGRAM_USERNAME / INSTAGRAM_PASSWORD missing from .env")

    def _rebuild():
        cl = ig_client.get_client(username, password)
        records = content_log.rebuild_from_instagram(cl, limit=limit)
        report = analytics.run_analysis_cycle(cl)
        return {
            "posts_recovered": len(records),
            "authors_matched": sum(1 for r in records if r.get("author")),
            "next_post_index": len(records),
            "analysis": report,
        }

    job_id = jobs.run_in_background("state-rebuild", _rebuild)
    return {"status": "started", "job_id": job_id}


@app.get("/diagnostics")
def diagnostics(x_api_key: str | None = Header(default=None)):
    """
    Container resource info — added while diagnosing ffmpeg getting SIGKILL'd (exit
    -9) on Railway. cgroup limits (what the container is actually capped at) matter
    more than /proc/meminfo's host-level totals, which can be misleading inside a
    container.
    """
    _check_key(x_api_key)
    info = {}

    try:
        meminfo = {}
        for line in open("/proc/meminfo"):
            parts = line.split(":")
            if len(parts) == 2:
                meminfo[parts[0].strip()] = parts[1].strip()
        info["proc_meminfo"] = {
            k: meminfo[k] for k in ("MemTotal", "MemFree", "MemAvailable") if k in meminfo
        }
    except Exception as e:
        info["proc_meminfo_error"] = str(e)

    for cgroup_path in [
        "/sys/fs/cgroup/memory.max",  # cgroup v2
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",  # cgroup v1
    ]:
        try:
            info[cgroup_path] = open(cgroup_path).read().strip()
        except Exception as e:
            info[f"{cgroup_path}_error"] = str(e)

    try:
        info["cpu_count"] = os.cpu_count()
    except Exception as e:
        info["cpu_count_error"] = str(e)

    # Which config actually reached the container. Names and lengths only, never
    # values: "I set that variable" and "the process can read that variable" keep
    # turning out to be different things (wrong service, wrong environment, an
    # unreferenced shared variable, or a stray space in the variable's name).
    expected = [
        "INSTAGRAM_USERNAME",
        "INSTAGRAM_PASSWORD",
        "INSTAGRAM_SESSION_JSON",
        "API_TRIGGER_KEY",
        "GROQ_API_KEY",
        "DATA_DIR",
    ]
    info["env"] = {
        name: {"set": bool(getenv_clean(name)), "chars": len(getenv_clean(name) or "")}
        for name in expected
    }
    # Near-misses: anything whose name looks related but isn't an exact match above,
    # which is what a typo or a trailing space in the key looks like from in here.
    info["env_related_keys"] = sorted(
        repr(k) for k in os.environ
        if ("INSTAGRAM" in k.upper() or "SESSION" in k.upper()) and k not in expected
    )
    info["session_file_present"] = ig_client.SESSION_FILE.exists()

    # Which instagrapi the running image actually built. The login path depends on
    # the version (<3.2.22 reads the password encryption key from an endpoint
    # Instagram now 404s), and "requirements.txt says X" and "the live container
    # runs X" diverge whenever a build is cached or a redeploy hasn't happened yet.
    try:
        import instagrapi

        info["instagrapi_version"] = instagrapi.__version__
    except Exception as e:
        info["instagrapi_version_error"] = str(e)

    return info


@app.get("/debug/burn")
def debug_burn(seconds: int = 20, x_api_key: str | None = Header(default=None)):
    """
    Synthetic CPU-bound block with no ffmpeg/subprocess involved — isolates whether
    reel generation's ~15s-then-502 failures (fixed duration across several very
    different ffmpeg configs) are actually about ffmpeg's memory/CPU use, or a
    platform-level "worker unresponsive" timeout that would kill ANY long
    synchronous request handler regardless of what it's doing.
    """
    _check_key(x_api_key)
    import time
    start = time.time()
    x = 0
    while time.time() - start < seconds:
        x += 1  # busy-loop, not time.sleep — mirrors a blocking subprocess.run more closely
    return {"seconds_requested": seconds, "elapsed": time.time() - start, "iterations": x}


@app.get("/health")
def health():
    return {"status": "ok"}
