"""Run the Thriver Companion wireframe and its local sample-data service."""
import argparse
import hashlib
from http import HTTPStatus
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from draft_contract import (
    VERSION, SURVEY_VERSION, PREVIOUS_SURVEY_VERSION, CONTRACT, Invalid, validate,
    report_input, answer_value, stage_display,
)
import legacy_v1

HERE = Path(__file__).resolve().parent
DEFAULT_PREVIEW = "shared"
POLICY_VERSION = "2026-11-18"
CURRENT_AGREEMENT = {"termsAccepted": True, "privacyAccepted": True,
                     "termsVersion": POLICY_VERSION, "privacyVersion": POLICY_VERSION}
PROGRAM_CONTEXTS = (DEFAULT_PREVIEW, "recovery-academy-platinum", "academy", "school", "companion")


class Conflict(Exception):
    pass


def require_current_permission(profile, agreement):
    if not 18 <= profile["age"] <= 125:
        raise Invalid("Choose an age from 18 to 125")
    if (type(agreement) is not dict or agreement != CURRENT_AGREEMENT or
            agreement["termsAccepted"] is not True or agreement["privacyAccepted"] is not True):
        raise Invalid("Both current agreements are required")


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # SQLite inherits private file permissions, including journal files.
    old = os.umask(0o077)
    try:
        with sqlite3.connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS assessment_drafts (
                owner_id TEXT NOT NULL, assessment_id TEXT NOT NULL, program_context TEXT NOT NULL,
                stage TEXT NOT NULL, answers_json TEXT NOT NULL, agreement_json TEXT NOT NULL,
                schema_version TEXT NOT NULL, revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY (owner_id, assessment_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS assessments (
                owner_id TEXT NOT NULL, assessment_id TEXT NOT NULL,
                schema_version TEXT NOT NULL, received_at TEXT NOT NULL,
                answers_json TEXT NOT NULL, profile_json TEXT NOT NULL,
                report_input_json TEXT NOT NULL,
                PRIMARY KEY (owner_id, assessment_id)
            )""")
            columns = [column[1] for column in db.execute("PRAGMA table_info(assessments)")]
            if "agreement_json" not in columns:
                db.execute("ALTER TABLE assessments ADD COLUMN agreement_json TEXT")
            if "revision" not in columns:
                db.execute("ALTER TABLE assessments ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
            allowed = ", ".join("'" + item + "'" for item in PROGRAM_CONTEXTS)
            definition = db.execute("select sql from sqlite_master where name='assessments'").fetchone()[0]
            if 'program_context' in columns and "'academy'" not in definition:
                # Keep the former constrained column as a historical entry value.
                # Renaming carries its constraint with it. The copy is atomic.
                db.execute("ALTER TABLE assessments RENAME COLUMN program_context TO original_program_context")
                columns.remove('program_context')
                columns.append('original_program_context')
            if "program_context" not in columns:
                db.execute(f"ALTER TABLE assessments ADD COLUMN program_context TEXT CHECK (program_context IN ({allowed}))")
                if "original_program_context" in columns:
                    db.execute("UPDATE assessments SET program_context=original_program_context")
    finally:
        os.umask(old)


def stable_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def report_metadata(received_at, survey_version):
    return {"surveyVersion": survey_version, "submittedAt": received_at,
            "dateCompleted": datetime.fromisoformat(received_at).date().isoformat()}


def persist_draft(path, owner, data, program, agreement, expected):
    if (not isinstance(data, dict) or set(data) != {"stage", "assessmentId", "answers", "schemaVersion"}
            or data["schemaVersion"] != VERSION or program not in PROGRAM_CONTEXTS
            or type(expected) is not int or agreement != CURRENT_AGREEMENT
            or agreement["termsAccepted"] is not True or agreement["privacyAccepted"] is not True):
        raise Invalid("Invalid draft")
    identifier, stage = data["assessmentId"], data["stage"]
    if (not isinstance(identifier, str)
            or not re.fullmatch(r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", identifier)
            or stage not in ("physical-progress", "cognitive-progress")):
        raise Invalid("Unknown checkpoint")
    fields = {"focusChoice", "activityLevel"} | {
        key for key, field in CONTRACT.items() if field["category"] == "symptoms"
        or (field["category"] == "capacity" and field.get("domain") == "physical")
    }
    if stage == "cognitive-progress":
        fields.update({"physicalPattern1", "physicalPattern2", "physicalPattern3"})
        fields.update(key for key, field in CONTRACT.items()
                      if field["category"] == "capacity" and field.get("domain") == "cognitive")
    if not isinstance(data["answers"], dict) or set(data["answers"]) != fields:
        raise Invalid("Incomplete checkpoint")
    answers = {key: answer_value(CONTRACT[key], data["answers"][key]) for key in fields}
    with sqlite3.connect(path, timeout=5) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM assessments WHERE owner_id=? AND assessment_id=?", (owner, identifier)).fetchone():
            raise Conflict("Assessment already submitted")
        row = db.execute("""SELECT program_context, stage, answers_json, revision FROM assessment_drafts
                            WHERE owner_id=? AND assessment_id=?""", (owner, identifier)).fetchone()
        if row and row[0] != program:
            raise Conflict("Wrong program")
        previous = json.loads(row[2]) if row else {}
        revision = row[3] if row else 0
        merged = {**previous, **answers}
        if not row or stage != row[1] or merged != previous:
            if expected != revision:
                raise Conflict("The draft has changed")
            revision += 1
            db.execute("""INSERT OR REPLACE INTO assessment_drafts
               (owner_id,assessment_id,program_context,stage,answers_json,agreement_json,schema_version,revision,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""", (owner, identifier, program, stage, stable_json(merged),
               stable_json(agreement), VERSION, revision, datetime.now(timezone.utc).isoformat()))
    return {"status":"draft-saved", "assessmentId":identifier, "stage":stage, "revision":revision,
            "questionCount":len(fields), "programContext":program, "schemaVersion":VERSION}


def persist(path, owner, identifier, answers, profile, version=VERSION, program_context=None, agreement=None, expected_revision=None, support_source=None):
    if support_source not in (None, "memberText", "focusChoice"):
        raise Invalid("Unknown support answer source")
    if support_source == "focusChoice" and answers["helpInRecovery"] != answers["focusChoice"]:
        raise Invalid("Support must match the chosen opening answer")
    encoded_answers, encoded_profile = stable_json(answers), stable_json(profile)
    encoded_agreement = stable_json(agreement) if agreement is not None else None
    now = datetime.now(timezone.utc)
    with sqlite3.connect(path, timeout=5) as db:
        db.execute("BEGIN IMMEDIATE")
        # An identical retry must not replace the original receipt time or duplicate a report.
        draft = db.execute("SELECT program_context FROM assessment_drafts WHERE owner_id=? AND assessment_id=?",
                           (owner, identifier)).fetchone()
        if draft and draft[0] != program_context:
            raise Conflict("Draft belongs to another program")
        previous = db.execute("""SELECT schema_version, answers_json, profile_json, program_context, agreement_json, revision, received_at, report_input_json FROM assessments
            WHERE owner_id = ? AND assessment_id = ?""", (owner, identifier)).fetchone()
        revision = 1
        if previous:
            old_version, old_answers, old_profile, old_program, old_agreement, revision, received_at, old_report = previous
            if (old_version, old_program, old_agreement) != (version, program_context, encoded_agreement):
                raise Conflict("Identifier was already used")
            snapshot = json.loads(old_report)
            survey_version = snapshot.get("surveyVersion", PREVIOUS_SURVEY_VERSION)
            old_source = snapshot.get("helpInRecovery", {}).get("source", "memberText")
            if support_source is None:
                support_source = old_source if answers.get("helpInRecovery") == answers.get("focusChoice") else "memberText"
            if (old_answers, old_profile, old_source) != (encoded_answers, encoded_profile, support_source):
                if version != VERSION or expected_revision != revision:
                    raise Conflict("The saved answers have changed")
                require_current_permission(profile, agreement)
                if support_source == "focusChoice" and old_source != "focusChoice":
                    raise Invalid("The support answer must come from the member")
                revision += 1
                report = stable_json(report_input(answers, profile, datetime.fromisoformat(received_at),
                                                  support_source, survey_version))
                db.execute("""UPDATE assessments SET answers_json=?, profile_json=?, report_input_json=?, revision=?
                    WHERE owner_id=? AND assessment_id=?""",
                    (encoded_answers, encoded_profile, report, revision, owner, identifier))
        else:
            if expected_revision not in (0, None):
                raise Conflict("Assessment was not found")
            if version != VERSION:
                raise Invalid("Historical assessment is read-only")
            # Earlier ages and agreements remain readable and replayable.
            require_current_permission(profile, agreement)
            if support_source == "focusChoice":
                raise Invalid("The support answer must come from the member")
            survey_version = SURVEY_VERSION
            received_at = now.isoformat()
            normalized_report = stable_json(report_input(answers, profile, now, support_source))
            db.execute("""INSERT INTO assessments (
                owner_id, assessment_id, schema_version, received_at, answers_json,
                profile_json, report_input_json, program_context, agreement_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", (
                owner, identifier, VERSION, now.isoformat(), encoded_answers, encoded_profile, normalized_report,
                program_context, encoded_agreement
            ))
        db.execute("DELETE FROM assessment_drafts WHERE owner_id=? AND assessment_id=?", (owner, identifier))
    receipt = {"status": "saved", "assessmentId": identifier, "questionCount": len(answers), "schemaVersion": version}
    if version == VERSION:
        receipt.update(report_metadata(received_at, survey_version))
    if program_context is not None:
        receipt["programContext"] = program_context
    if expected_revision is not None:
        receipt["revision"] = revision
    return receipt


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # Avoid writing addresses, URLs, or submitted details to access logs.

    def reply(self, code, body, content_type="application/json", cookie=None):
        if content_type == "application/json":
            body = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        item = cookie.get(self.server.cookie_name)
        if item and re.fullmatch(r"[a-f0-9]{64}", item.value):
            return item.value
        return None

    def do_GET(self):
        route = urlsplit(self.path)
        if self.headers.get("Host") != self.server.authority:
            return self.reply(404, {})
        draft_match = re.fullmatch(r"/api/assessment-drafts/([a-f0-9-]{36})", route.path)
        if draft_match:
            return self.serve_draft(draft_match[1], route.query)
        match = re.fullmatch(r"/api/assessments/([a-f0-9-]{36})(/stage)?", route.path)
        if match:
            token = self.token()
            if not token or self.headers.get("X-Assessment-Reader") != "same-origin":
                return self.reply(403, {})
            owner = hashlib.sha256(token.encode()).hexdigest()
            with sqlite3.connect(self.server.database) as db:
                if match[2]:
                    row = db.execute("""SELECT schema_version, answers_json, received_at, program_context FROM assessments
                                        WHERE owner_id=? AND assessment_id=?""", (owner, match[1])).fetchone()
                    if not row or row[0] not in (VERSION, legacy_v1.VERSION):
                        return self.reply(404, {})
                    answer = json.loads(row[1]).get("activityLevel")
                    if row[0] == legacy_v1.VERSION:
                        options = legacy_v1.CONTRACT["activityLevel"]["options"]
                        if answer not in options:
                            return self.reply(404, {})
                        answer = options.index(answer) + 1
                    if type(answer) is not int or not 1 <= answer <= 6:
                        return self.reply(404, {})
                    return self.reply(200, {"assessmentId": match[1], "schemaVersion": row[0],
                                            **({"surveyVersion": "NSHA v1 · original 32-question form"} if row[0] == legacy_v1.VERSION else {}),
                                            "dateCompleted": datetime.fromisoformat(row[2]).date().isoformat(),
                                            "programContext": row[3], "overallCapacity": stage_display(answer)})
                row = db.execute("""SELECT answers_json, profile_json, agreement_json, revision, program_context, report_input_json, received_at
                    FROM assessments WHERE owner_id=? AND assessment_id=? AND schema_version=?""",
                    (owner, match[1], VERSION)).fetchone()
            if not row or not row[2]:
                return self.reply(404, {})
            snapshot = json.loads(row[5])
            return self.reply(200, {"assessmentId":match[1], "answers":json.loads(row[0]),
                                    "profile":json.loads(row[1]), "agreement":json.loads(row[2]),
                                    "revision":row[3], "programContext":row[4], "schemaVersion":VERSION,
                                    **report_metadata(row[6], snapshot.get("surveyVersion", PREVIOUS_SURVEY_VERSION)),
                                    "supportSource":snapshot.get("helpInRecovery", {}).get("source", "memberText")})
        if route.path not in ("/", "/index.html"):
            directory = self.server.html.parent
            resource = self.server.assets.get(route.path.rstrip("/"))
            if resource is None:
                return self.reply(404, {})
            try:
                data = (directory / resource).read_bytes()
            except OSError:
                return self.reply(404, {})
            return self.reply(200, data, mimetypes.guess_type(resource)[0] or "application/octet-stream")
        contexts = parse_qs(route.query, keep_blank_values=True).get("program", [DEFAULT_PREVIEW])
        if len(contexts) != 1 or contexts[0] not in PROGRAM_CONTEXTS:
            return self.reply(400, {"error": "unknown_preview"})
        cookie = None
        token = self.token()
        if not token:
            token = secrets.token_hex(32)
            cookie = self.server.cookie_name + "=" + token + "; Path=/; HttpOnly; SameSite=Strict"
        try:
            # Opaque cache scope changes with the session. The HTTP-only cookie owns the records.
            scope = hashlib.sha256(("tab:" + token).encode()).hexdigest()[:32]
            page = connected_html(self.server.html, contexts[0], scope)
        except (OSError, ValueError):
            return self.reply(503, {"error": "wireframe_unavailable"})
        return self.reply(200, page, "text/html; charset=utf-8", cookie)

    def serve_draft(self, identifier, query, discard=False):
        token = self.token()
        if not token or self.headers.get("X-Assessment-Reader") != "same-origin":
            return self.reply(403, {})
        programs = parse_qs(query, keep_blank_values=True).get("program", [])
        if len(programs) != 1 or programs[0] not in PROGRAM_CONTEXTS:
            return self.reply(400, {})
        params = (hashlib.sha256(token.encode()).hexdigest(), identifier, programs[0], VERSION)
        try:
            with sqlite3.connect(self.server.database) as db:
                if discard:
                    db.execute("""DELETE FROM assessment_drafts WHERE owner_id=? AND assessment_id=?
                                  AND program_context=? AND schema_version=?""", params)
                    return self.reply(200, {})
                row = db.execute("""SELECT stage,answers_json,agreement_json,revision FROM assessment_drafts
                              WHERE owner_id=? AND assessment_id=? AND program_context=? AND schema_version=?""", params).fetchone()
        except sqlite3.Error:
            return self.reply(503, {})
        if not row or json.loads(row[2]) != CURRENT_AGREEMENT:
            return self.reply(404, {})
        return self.reply(200, {"stage":row[0], "answers":json.loads(row[1]), "revision":row[3],
                                "assessmentId":identifier, "programContext":programs[0], "schemaVersion":VERSION})

    def do_DELETE(self):
        route = urlsplit(self.path)
        match = re.fullmatch(r"/api/assessment-drafts/([a-f0-9-]{36})", route.path)
        if not match or self.headers.get("Host") != self.server.authority:
            return self.reply(404, {})
        if self.headers.get("Origin") != "http://" + self.server.authority:
            return self.reply(403, {})
        return self.serve_draft(match[1], route.query, discard=True)

    def do_POST(self):
        if self.headers.get("Host") != self.server.authority or self.path not in ("/api/assessments","/api/assessment-drafts"):
            return self.reply(404, {})
        token = self.token()
        if self.headers.get("Origin") != "http://" + self.server.authority or not token:
            return self.reply(403, {"error": "invalid_origin_or_session"})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "expected_json"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if not 0 < size <= 32768:
            return self.reply(413, {"error": "invalid_size"})
        try:
            data = json.loads(self.rfile.read(size).decode("utf-8"))
            version = data.get("schemaVersion") if isinstance(data, dict) else None
            program_context = None
            if isinstance(data, dict) and "programContext" in data:
                program_context = data.pop("programContext")
                if program_context not in PROGRAM_CONTEXTS:
                    raise Invalid("Invalid preview context")
            agreement = data.pop("agreement", None) if isinstance(data, dict) else None
            expected_revision = None
            if isinstance(data, dict) and "expectedRevision" in data:
                expected_revision = data.pop("expectedRevision")
                if type(expected_revision) is not int or expected_revision < 0:
                    raise Invalid("Invalid assessment revision")
            owner = hashlib.sha256(token.encode()).hexdigest()
            if self.path == "/api/assessment-drafts":
                receipt = persist_draft(self.server.database, owner, data, program_context, agreement, expected_revision)
            else:
                support_source = data.pop("supportSource", None) if version == VERSION else None
                validator = legacy_v1.validate if version == legacy_v1.VERSION else validate
                identifier, answers, profile = validator(data)
                receipt = persist(self.server.database, owner, identifier, answers, profile, version, program_context, agreement, expected_revision, support_source)
        except (Invalid, legacy_v1.Invalid, json.JSONDecodeError, UnicodeError, RecursionError):
            return self.reply(422, {"error": "invalid_assessment"})
        except Conflict:
            return self.reply(409, {"error": "identifier_conflict"})
        except sqlite3.Error:
            return self.reply(503, {"error": "save_unavailable"})
        return self.reply(HTTPStatus.OK, receipt)


def connected_html(html, program_context=DEFAULT_PREVIEW, session_scope=""):
    source = html.read_text()
    if '<meta name="assessment-backend"' in source or "</head>" not in source or "</html>" not in source:
        raise ValueError("Expected the standalone, unconfigured onboarding HTML.")
    marker = ('<meta name="assessment-backend" content="' + VERSION +
              '"><meta name="assessment-program" content="' + program_context +
              '"><meta name="assessment-session" content="' + session_scope + '"></head>')
    return source.replace("</head>", marker, 1).encode("utf-8")


def create_server(html, database, port):
    connected_html(html)
    initialize(database)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.authority = "127.0.0.1:" + str(server.server_port)
    server.cookie_name = "thriver_wireframe_" + str(server.server_port)
    # Only publish the frontend files. The backend and its SQLite records stay private.
    server.assets = {}
    for pattern in ("*.js", "styles.css", "assets/*.woff", "assets/neuro/*.png",
                    "thriver-companion/*/*/index.html"):
        for path in html.parent.glob(pattern):
            relative = path.relative_to(html.parent).as_posix()
            server.assets["/" + relative] = relative
            if relative.endswith("/index.html"):
                server.assets["/" + relative.rsplit("/", 1)[0]] = relative
    server.html = html
    server.database = database
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=HERE / "local-data" / "assessments.sqlite3")
    parser.add_argument("--html", type=Path, default=HERE.parent / "index.html")
    parser.add_argument("--port", type=int, default=8741)
    args = parser.parse_args()
    with create_server(args.html, args.database, args.port) as app:
        print("Local wireframe: http://" + app.authority + "/", flush=True)
        print("Sample submissions are saved in " + str(args.database.resolve()), flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass
