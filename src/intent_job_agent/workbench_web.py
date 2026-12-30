"""Local read-only UI. Never use a request parameter as a filesystem path."""

import argparse
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import webbrowser
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import yaml

from .config import Settings
from .workbench import connect, private
from .workbench_alerts import POLICY, observe
from .workbench_report import report
from .workbench_review import history, save, statuses


def public_link(url):
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return None
    try:
        p = urlsplit(url)
        if p.scheme != "https" or p.port not in (None, 443) or p.username is not None:
            return None
        host = p.hostname or ""
        if not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}", host):
            return None
        if host.endswith((".local", ".localhost", ".internal", ".home", ".test", ".invalid", ".arpa")):
            return None
        return url
    except ValueError:
        return None


def lead_link(row, hosts):
    from .discovery_eligibility import MID_SENIOR, _location
    from .discovery_roles import roles
    from .workbench_evidence import REGION, SENIOR, STATE

    url = public_link(row.get("url"))
    title = row["title"]
    if not url or urlsplit(url).hostname != hosts.get(row["company"]):
        return None
    if MID_SENIOR.search(title) or SENIOR.search(title) or not roles(title):
        return None
    for location in row["locations"]:
        evidence = []
        _location(evidence, location, True)
        status = evidence[0]["status"]
        if status == "met" or (status == "review" and (REGION.search(location) or STATE.search(location))):
            return url
    return None


def snapshot(state):
    with closing(private(state)) as db:
        db.execute("BEGIN")
        health = json.loads(db.execute("SELECT value FROM meta WHERE key='health'").fetchone()[0])
        pulse = db.execute("SELECT at,condition FROM pulses ORDER BY at DESC LIMIT 1").fetchone()
        health["pulse"] = dict(pulse) if pulse else None
        health["receipts"] = dict(db.execute("SELECT status,count(*) FROM attempts GROUP BY status"))
        latest = {}
        for row in db.execute("""SELECT post,kind,recovery,baseline FROM events
                WHERE kind IN ('new','changed','reopened','baseline') ORDER BY run"""):
            latest[row["post"]] = dict(row)
        scores = {
            post: dict(priority=p, families=json.loads(f), reasons=json.loads(r))
            for post, p, f, r in db.execute("SELECT post,priority,families,reasons FROM evidence")
        }
        actions = statuses(db)
        cards = []
        fresh = {row[0] for row in db.execute("SELECT DISTINCT post FROM events WHERE kind='new' AND baseline=0")}
        for r in db.execute("""SELECT post,version,first_seen,seen,scope,url,
            json_extract(data,'$.title') title,json_extract(data,'$.company') company,
            json_extract(data,'$.location') location,json_extract(data,'$.source') source
            FROM cards ORDER BY first_seen DESC,post"""):
            card = {**dict(r), **latest.get(r["post"], {})}
            card["short"] = hashlib.sha256(card["post"].encode()).hexdigest()[:10]
            card["fresh"] = r["post"] in fresh
            card["url"] = public_link(r["url"])
            card.update(scores[r["post"]])
            card.update(actions[r["post"]])
            cards.append(card)
        hosts = yaml.safe_load(POLICY.read_text(encoding="utf8")).get("topic_hosts", {})
        leads = []
        for source, data in db.execute("SELECT source,data FROM leads ORDER BY source,url"):
            row = json.loads(data)
            leads.append(
                dict(
                    source=source,
                    title=row["title"],
                    company=row["company"],
                    location=", ".join(row["locations"]),
                    url=lead_link(row, hosts),
                    reported=row.get("source_reported_at"),
                )
            )
        return dict(cards=cards, leads=leads, health=health)


def detail(state, post, version, source=None):
    with closing(private(state)) as db:
        db.execute("BEGIN")
        entry = db.execute("SELECT data,scope FROM cards WHERE post=? AND version=?", (post, version)).fetchone()
        if not entry:
            return None
        proof = None
        if source:
            from .discovery_latency import publication

            try:
                with closing(connect(source, True)) as src:
                    src.execute("BEGIN")
                    proof = publication(src, entry["scope"], post, datetime.now(UTC))
            except (sqlite3.Error, OSError, ValueError):
                pass
        paths = [
            dict(scope=s, url=public_link(u))
            for s, u in db.execute("SELECT scope,url FROM paths WHERE post=?", (post,))
        ]
        items = db.execute("SELECT items FROM evidence WHERE post=? AND version=?", (post, version)).fetchone()
        return dict(
            publication=proof,
            history=history(db, post),
            evidence=json.loads(items[0]),
            description=json.loads(entry[0])["description"],
            paths=paths,
        )


def timeline(now, policy, ticks):
    zone = ZoneInfo(policy.timezone)
    start = now.astimezone(zone).replace(hour=policy.start_hour, minute=0, second=0, microsecond=0)
    actual = {datetime.fromisoformat(slot): state for slot, state in ticks}
    result = []
    for i in range((policy.end_hour - policy.start_hour) * 2 + 1):
        at = start + timedelta(minutes=i * 30)
        default = "future" if now < at else "due" if now < at + timedelta(minutes=5) else "missing"
        result.append((at.strftime("%H:%M"), actual.get(at, default)))
    return result


def monitor(source):
    if not source:
        return None
    policy = Settings.load(POLICY.with_name("default.yaml")).discovery.schedule
    with closing(connect(source, True)) as db:
        db.execute("BEGIN")
        ticks = db.execute("SELECT slot,state FROM discovery_ticks ORDER BY slot DESC LIMIT 100").fetchall()
        runs = db.execute("SELECT coalesce(sum(last_complete_run),0) FROM discovery_sources").fetchone()[0]
    return dict(slots=timeline(datetime.now(UTC), policy, ticks), latest=ticks[0][0] if ticks else None, runs=runs)


def server(
    state,
    port=0,
    *,
    review=False,
    source=None,
    status=None,
    resume_digest=None,
    application_cache=None,
    public_questions=False,
    development=None,
):
    if public_questions:
        if application_cache is not None or not review or not resume_digest:
            raise ValueError("Public questions require isolated review mode")
        application_cache = state / "workbench.sqlite"
    fetching = threading.Lock()
    token = secrets.token_urlsafe(32) if review else None

    draft_secret = secrets.token_bytes(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, result, kind="application/json", code=200):
            data = (json.dumps(result, ensure_ascii=False) if kind == "application/json" else result).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; "
                "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def allowed(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}" and self.headers.get(
                "Sec-Fetch-Site"
            ) in (None, "same-origin", "none")

        def do_POST(self):
            if (
                not token
                or not self.allowed()
                or self.path
                not in (
                    "/review",
                    "/draft",
                    "/reopen",
                    "/archives",
                    "/attachment",
                    "/rehearsal",
                    "/application-check",
                    "/application-follow-up",
                    "/application-fetch",
                    "/application-decision",
                )
                or (self.path in ("/application-fetch", "/application-decision") and not public_questions)
                or (self.path != "/review" and not resume_digest)
                or (self.path in ("/application-check", "/application-follow-up") and application_cache is None)
                or self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"
                or self.headers.get("X-Inbox") != token
                or self.headers.get("Content-Type") != "application/json"
            ):
                # Avoid a Windows reset when the client is still sending a small body.
                self.close_connection = True
                self.reply(None, code=403)
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if 0 < size <= 16384:
                        self.connection.settimeout(0.1)
                        self.rfile.read1(size)
                except (ValueError, OSError):
                    pass
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError
                payload = json.loads(self.rfile.read(size))
                if self.path == "/rehearsal":
                    from .rehearsal import review

                    result = review(state, payload, resume_digest, draft_secret)
                elif self.path == "/application-fetch":
                    from .workbench_prep import fetch_questions

                    if not fetching.acquire(blocking=False):
                        return self.reply(None, code=409)
                    try:
                        result = fetch_questions(
                            state,
                            payload,
                            resume_digest,
                            draft_secret,
                            yaml.safe_load(POLICY.read_text(encoding="utf8"))["question_timeout"],
                        )
                    except (KeyError, TypeError, AttributeError, RecursionError):
                        return self.reply(None, code=409)
                    finally:
                        fetching.release()
                elif self.path in ("/application-check", "/application-follow-up", "/application-decision"):
                    from .workbench_prep import application_check

                    try:
                        result = application_check(
                            state,
                            payload,
                            resume_digest,
                            draft_secret,
                            application_cache,
                            edit=self.path == "/application-follow-up",
                            decision=self.path == "/application-decision",
                        )
                    except (KeyError, TypeError):
                        return self.reply(None, code=409)
                elif self.path == "/attachment":
                    from .resume_draft import download

                    result = download(state, payload, resume_digest, draft_secret)
                elif self.path in ("/draft", "/reopen", "/archives"):
                    import subprocess

                    from .resume_draft import archives, generate, reopen

                    if self.path != "/draft":
                        if not isinstance(payload, dict) or type(payload.get("expected")) is not int:
                            raise ValueError
                        expected = payload.pop("expected")

                    if (
                        not isinstance(payload, dict)
                        or (
                            set(payload) != {"post", "version"}
                            and not (self.path == "/reopen" and set(payload) == {"post", "version", "name"})
                        )
                        or not all(isinstance(v, str) for v in payload.values())
                    ):
                        raise ValueError
                    try:
                        if self.path == "/archives":
                            result = archives(state, payload["post"], payload["version"], resume_digest, expected)
                        elif self.path == "/reopen":
                            result = reopen(
                                state,
                                payload["post"],
                                payload["version"],
                                resume_digest,
                                draft_secret,
                                payload.get("name"),
                                expected,
                            )
                        else:
                            result = generate(state, payload["post"], payload["version"], resume_digest, draft_secret)
                    except (KeyError, TypeError, subprocess.TimeoutExpired):
                        return self.reply(None, code=409)
                else:
                    result = save(state, payload)
            except (ValueError, sqlite3.Error, OSError):
                return self.reply(None, code=409)
            return self.reply(result)

        def do_GET(self):
            if not self.allowed():
                return self.reply(None, code=403)
            path, _, query = self.path.partition("?")
            if path == "/development":
                from .development import page

                return self.reply(page(development), "text/html")
            if path in ("/", "/app.js"):
                name, kind = ("workbench.html", "text/html") if path == "/" else ("workbench.js", "text/javascript")
                return self.reply(Path(__file__).with_name(name).read_text(encoding="utf-8"), kind)
            if path == "/monitor":
                try:
                    return self.reply(dict(sync=status, plan=monitor(source)))
                except (OSError, ValueError, sqlite3.Error):
                    return self.reply(dict(sync=status, plan=None))
            if path in ("/packet", "/replay"):
                from .workbench_prep import packet, replay

                if not token:
                    return self.reply(None, code=403)
                try:
                    if path == "/replay":
                        return self.reply(replay(state))
                    args = parse_qs(query)
                    item = packet(state, args["post"][0], args["version"][0])
                    if item:
                        item["url"] = public_link(item["url"])
                    return self.reply(item)
                except (KeyError, ValueError, sqlite3.Error, OSError):
                    return self.reply(None, code=409)
            if path == "/metrics":
                return self.reply(report(state))
            if path == "/health":
                with closing(private(state)) as db:
                    h = json.loads(db.execute("SELECT value FROM meta WHERE key='health'").fetchone()[0])
                    return self.reply(
                        dict(
                            at=h["read_at"],
                            slot=(h.get("tick") or {}).get("slot"),
                            added=h["added"],
                            active=h["active"],
                            runs=sum(x["run"] for x in h["sources"].values()),
                        )
                    )
            if path == "/feed":
                try:
                    return self.reply(
                        snapshot(state)
                        | dict(
                            token=token,
                            live=bool(source),
                            drafts=bool(resume_digest and token),
                            public_questions=public_questions,
                            application_cache=bool(token and resume_digest and application_cache),
                        )
                    )
                except (OSError, sqlite3.Error, TypeError, ValueError):
                    return self.reply(None, code=503)
            if path == "/detail":
                q = parse_qs(query)
                return self.reply(detail(state, q.get("post", [""])[0], q.get("version", [""])[0], source))
            return self.reply(None, code=404)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--public-questions", action="store_true")
    parser.add_argument("--development", type=Path, help="Read-only local development snapshot")
    parser.add_argument("--resume-library-sha256")
    parser.add_argument(
        "--application-cache", type=Path, help="Read saved Greenhouse questions from a local agent SQLite file"
    )
    args = parser.parse_args()
    stop = threading.Event()
    if args.source:
        delay = max(10, yaml.safe_load(POLICY.read_text(encoding="utf8"))["poll_seconds"])
        status = {"text": "正在同步"}

        def watch():
            while not stop.is_set():
                try:
                    result = observe(args.source, args.state, datetime.now(UTC))
                    status["text"] = "已同步" if result is not None else "其他进程正在处理"
                except (ValueError, OSError, sqlite3.Error, yaml.YAMLError):
                    status["text"] = "同步失败，稍后自动重试"
                stop.wait(delay)

        threading.Thread(target=watch, daemon=True).start()
    with server(
        args.state,
        resume_digest=args.resume_library_sha256,
        application_cache=args.application_cache,
        public_questions=args.public_questions,
        development=args.development,
        review=args.review,
        source=args.source,
        status=status if args.source else None,
    ) as http:
        print(f"http://127.0.0.1:{http.server_port}/", flush=True)
        if args.open:
            webbrowser.open(f"http://127.0.0.1:{http.server_port}/")
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == "__main__":
    main()
