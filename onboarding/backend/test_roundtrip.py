"""Exercise only synthetic records over an ephemeral loopback server."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import uuid

import server


def run(test):
    html = test / 'page.html'
    html.write_text('<html><head></head><body>First revision</body></html>')
    db = test / "sample.sqlite3"
    # Simulate opening a database created by the original untagged wireframe.
    with sqlite3.connect(db) as conn:
        conn.execute("""create table assessments (owner_id text not null, assessment_id text not null,
             schema_version text not null, received_at text not null, answers_json text not null,
             profile_json text not null, report_input_json text not null,
             primary key (owner_id,assessment_id))""")
    app = server.create_server(html, db, 0)
    thread = threading.Thread(target=app.serve_forever, daemon=True)
    thread.start()

    def get(path="/", headers=None):
        conn = http.client.HTTPConnection(app.authority, timeout=5)
        conn.request("GET", path, headers=headers or {})
        response = conn.getresponse()
        result = response.status, response.getheader("Set-Cookie"), response.read()
        conn.close()
        return result

    status, header, body = get()
    assert status == 200 and b'<meta name="assessment-backend" content="nsha-draft-2026-10-15">' in body
    assert b'<meta name="assessment-program" content="shared">' in body
    assert b'<meta name="assessment-program" content="companion">' in get('/?program=companion')[2]
    assert get('/?program=unknown')[0] == 400
    assert get('/?program=companion&program=recovery-academy-platinum')[0] == 400
    assert "HttpOnly; SameSite=Strict" in header
    html.write_text('<html><head></head><body>Second revision</body></html>')
    assert b'Second revision' in get()[2]
    cookie = header.split(';')[0]
    assert get('/api/assessments')[0] == 404
    assert get('/local-data/assessments.sqlite3')[0] == 404

    answers = {}
    for key, field in server.CONTRACT.items():
        if field["category"] == "symptoms":
            answers[key] = []
        elif field["category"] == "text":
            answers[key] = "One sample answer."
        else:
            answers[key] = field["options"][0]
    answers.update(
        cognitiveSymptoms=["Mood Swings"], emotionalSymptoms=["Mood Swings"], cognitiveCapacity1="0",
        cognitivePattern1=server.CONTRACT["cognitivePattern1"]["options"][1],
        emotionalPattern3=server.CONTRACT["emotionalPattern3"]["options"][4]
    )
    profile = dict(firstName="Test", lastName="Person", email="test@example.invalid", age=30,
                   illnessYears="50+", illnessMonths=0, assessmentConsent=True)
    payload = dict(assessmentId=str(uuid.uuid4()), schemaVersion=server.VERSION, answers=answers, profile=profile, programContext=server.DEFAULT_PREVIEW, agreement=server.CURRENT_AGREEMENT)

    def post(data, headers=None):
        conn = http.client.HTTPConnection(app.authority, timeout=5)
        used_headers = dict(Cookie=cookie, Origin="http://" + app.authority)
        if headers:
            used_headers.update(headers)
        used_headers["Content-Type"] = "application/json"
        conn.request("POST", "/api/assessments", json.dumps(data).encode(), used_headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    assert post(payload, {"Origin": "https://unrelated.example"})[0] == 403
    assert post(payload, {"Cookie": ""})[0] == 403
    invalids = [dict(payload, agreement=None), dict(payload, agreement=dict(server.CURRENT_AGREEMENT, privacyAccepted=False))]
    for key in server.CONTRACT:
        invalid = deepcopy(payload)
        del invalid["answers"][key]
        invalids.append(invalid)
    for key, value in [("cognitiveCapacity1", True), ("cognitiveCapacity1", "6"),
                       ("physicalCapacity2", None), ("helpInRecovery", "   "), ("helpInRecovery","a"*251), ("cognitivePattern1", 6), ("goalChoice", "Other"),
                       ("personalWin", ""), ("physicalSymptoms", ["Headaches", "Headaches"]),
                       ("cognitiveSymptoms", "None"), ("physicalSymptoms", ["Unknown"])]:
        invalid = deepcopy(payload)
        invalid["answers"][key] = value
        invalids.append(invalid)
    for key, value in [("assessmentConsent", False), ("age", True), ("email", "test"), ("firstName", ""), ("illnessYears", 50), ("illnessMonths", 12), ("illnessMonths", False)]:
        invalid = deepcopy(payload)
        invalid["profile"][key] = value
        invalids.append(invalid)
    invalids.extend(dict(payload, programContext=x) for x in [None, "platinum", True, [], {}, ""])
    invalids.extend(dict(payload, supportSource=x) for x in ["focusChoice", "unknown"])
    assert all(post(invalid)[0] == 422 for invalid in invalids)
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(post, [payload] * 3))
    def expected_receipt(data, actual):
        submitted = datetime.fromisoformat(actual["submittedAt"])
        assert submitted.utcoffset().total_seconds() == 0
        receipt = dict(status="saved", assessmentId=data["assessmentId"], schemaVersion=server.VERSION,
                       questionCount=39, surveyVersion=server.SURVEY_VERSION,
                       dateCompleted=submitted.date().isoformat(), submittedAt=actual["submittedAt"])
        if "programContext" in data:
            receipt["programContext"] = data["programContext"]
        return receipt
    receipt = expected_receipt(payload, responses[0][1])
    assert responses == [(200, receipt)] * 3
    edited = deepcopy(payload)
    edited["profile"]["firstName"] = "Changed"
    assert post(edited)[0] == 409
    with sqlite3.connect(db) as connection:
        total, = connection.execute("select count(*) from assessments").fetchone()
        assert total == 1
        a, p, r = map(json.loads, connection.execute(
            "select answers_json, profile_json, report_input_json from assessments").fetchone())
    assert len(a) == 39 and len(p) == 7 and p["assessmentConsent"] is True
    assert a["physicalSymptoms"] == [] and a["cognitiveCapacity1"] == 0
    assert a["cognitivePattern1"] == 2 and a["emotionalPattern3"] == 5
    assert r["polarity"]["cognitive"][0]["choiceOrdinal"] == 2 and r["polarity"]["emotional"][2]["choiceOrdinal"] == 5
    assert len(r["capacities"]["physical"]) == len(r["capacities"]["cognitive"]) == len(r["capacities"]["emotional"]) == 7
    assert [len(r["polarity"][domain]) for domain in ["physical", "cognitive", "emotional"]] == [4,2,4]
    assert r["overallCapacity"]["choiceOrdinal"] == 1
    assert r["overallCapacity"]["color"] == "Red"
    assert r["polarityAverages"] == {"physical": 1, "cognitive": 1.5, "emotional": 2}
    assert r["capacityAverages"] == {"physical": 0, "cognitive": 0, "emotional": 0}
    assert r["capacities"]["emotional"][6]["coachLabel"] == "Tolerating Uncertainty"
    assert [r[k] for k in ("surveyVersion","dateCompleted","submittedAt")] == [receipt[k] for k in ("surveyVersion","dateCompleted","submittedAt")]
    assert r["basicInfo"]["illnessYears"] == p["illnessYears"] == "50+" and p["illnessMonths"] == 0
    assert r["basicInfo"]["illnessDurationAtLeast"] and r["basicInfo"]["illnessDurationMonths"] == 600
    assert r["symptoms"]["emotional"] == r["symptoms"]["cognitive"] == ["Mood Swings"]
    assert r["personalWin"] == {"text": "One sample answer."}
    assert r["helpInRecovery"] == {"text": "One sample answer.", "source": "memberText"}
    assert r["preferences"]["goalChoice"] == "Getting back to work"
    # A second session can never access or overwrite the first session's receipt or data.
    other_cookie = get()[1].split(';')[0]
    other_status, other_receipt = post(edited, {"Cookie": other_cookie})
    assert other_cookie != cookie and (other_status, other_receipt) == (200, expected_receipt(edited, other_receipt))
    with sqlite3.connect(db) as connection:
        rows = connection.execute("select owner_id,profile_json from assessments").fetchall()
    assert len(rows) == 2 and rows[0][0] != rows[1][0]
    # The same answers get distinct tier handoffs without changing report/assessment content.
    assert post(dict(payload, programContext="companion"))[0] == 409
    companion_payload = dict(payload, assessmentId=str(uuid.uuid4()), programContext="companion")
    companion_status, companion_receipt = post(companion_payload)
    assert (companion_status, companion_receipt) == (200, expected_receipt(companion_payload, companion_receipt))
    with sqlite3.connect(db) as connection:
        stored = connection.execute("select program_context,answers_json,profile_json,report_input_json from assessments where assessment_id in (?,?) and owner_id=?",
            (payload["assessmentId"],companion_payload["assessmentId"],hashlib.sha256(cookie.split("=")[1].encode()).hexdigest())).fetchall()
    assert {row[0] for row in stored} == {"companion",server.DEFAULT_PREVIEW}
    assert stored[0][1:3] == stored[1][1:3]
    first, second = [json.loads(row[3]) for row in stored]
    del first["submittedAt"], second["submittedAt"]
    assert first == second
    # Edits revise an owned record in place. A delayed request cannot undo a later change.
    path = '/api/assessments/' + companion_payload["assessmentId"]
    owner_session = {"Cookie":cookie, "X-Assessment-Reader":"same-origin"}
    assert get(path)[0] == 403
    assert get(path, dict(owner_session, Cookie=other_cookie))[0] == 404
    before = json.loads(get(path, owner_session)[2])
    correction = dict(companion_payload, profile=dict(profile, firstName="Updated"), expectedRevision=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(post,[correction,correction])) == [(200,dict(companion_receipt,revision=2))] * 2
    assert post(dict(companion_payload,expectedRevision=0))[0] == 409
    assert post(dict(correction,expectedRevision=False))[0] == 422
    after = json.loads(get(path, owner_session)[2])
    assert before["assessmentId"] == after["assessmentId"] and after["revision"] == 2
    assert after["profile"]["firstName"] == "Updated"
    assert before["supportSource"] == after["supportSource"] == "memberText"
    assert after["answers"]["helpInRecovery"] == "One sample answer."
    with sqlite3.connect(db) as connection:
        received, report = connection.execute("SELECT received_at,report_input_json FROM assessments WHERE assessment_id=?",
            (companion_payload["assessmentId"],)).fetchone()
        assert json.loads(report)["basicInfo"]["firstName"] == "Updated"
        assert json.loads(report)["submittedAt"] == received
    # Equal text alone cannot turn a member's typed answer into an opening-choice response.
    matching = dict(correction, expectedRevision=2, answers=dict(answers, helpInRecovery=answers['focusChoice']))
    assert post(matching)[1]['revision'] == 3
    assert json.loads(get(path,owner_session)[2])['supportSource'] == 'memberText'
    adopted = dict(matching, expectedRevision=3, supportSource='focusChoice')
    assert post(adopted)[0] == 422
    saved = json.loads(get(path,owner_session)[2])
    assert saved['supportSource'] == 'memberText' and saved['answers']['helpInRecovery'] == answers['focusChoice']
    assert post(matching)[1]['revision'] == 3
    assert post(dict(adopted,assessmentId=str(uuid.uuid4()),expectedRevision=0))[0] == 422
    assert all(saved[key] == companion_receipt[key] for key in ("surveyVersion","dateCompleted","submittedAt"))
    # Read and replay a saved draft whose original UI supplied its support answer.
    with sqlite3.connect(db) as connection:
        report = json.loads(connection.execute("SELECT report_input_json FROM assessments WHERE assessment_id=?", (matching["assessmentId"],)).fetchone()[0])
        del report["surveyVersion"], report["dateCompleted"]
        report["helpInRecovery"]["source"] = "focusChoice"
        connection.execute("UPDATE assessments SET report_input_json=? WHERE assessment_id=?",
                           (server.stable_json(report), matching["assessmentId"]))
    old_draft = json.loads(get(path,owner_session)[2])
    assert old_draft["surveyVersion"] == server.PREVIOUS_SURVEY_VERSION and old_draft["supportSource"] == "focusChoice"
    assert post(adopted)[1]["revision"] == 3
    updated = dict(correction, expectedRevision=3, supportSource="memberText",
                   profile=dict(profile,illnessYears=2,illnessMonths=5))
    assert post(updated)[1]["surveyVersion"] == server.PREVIOUS_SURVEY_VERSION
    with sqlite3.connect(db) as connection:
        report = json.loads(connection.execute("SELECT report_input_json FROM assessments WHERE assessment_id=?", (matching["assessmentId"],)).fetchone()[0])
        assert report["basicInfo"]["illnessDurationMonths"] == 29 and not report["basicInfo"]["illnessDurationAtLeast"]
    # Legacy untagged draft and retry never become Platinum merely by omission.
    untagged = dict(payload, assessmentId=str(uuid.uuid4()))
    del untagged["programContext"]
    initial = post(untagged)
    assert initial == post(untagged) == (200, expected_receipt(untagged, initial[1]))
    assert post(dict(untagged, programContext=server.DEFAULT_PREVIEW))[0] == 409
    with sqlite3.connect(db) as connection:
        assert connection.execute("select program_context from assessments where assessment_id=?", (untagged["assessmentId"],)).fetchone() == (None,)
    # Seed an already-submitted historical row using the frozen v1 decoder.
    legacy = server.legacy_v1
    old_answers = {k: [] if f.get("multi") else f["options"][0] for k,f in legacy.CONTRACT.items()}
    old_answers["activityLevel"] = legacy.CONTRACT["activityLevel"]["options"][-1]
    old_answers["cognitivePattern1"] = legacy.CONTRACT["cognitivePattern1"]["options"][1]
    old_answers["emotionalPattern3"] = legacy.CONTRACT["emotionalPattern3"]["options"][5]
    old_profile = dict(firstName="Old", lastName="Sample", email="old@example.invalid", age=20,
                       illnessLength="two years", assessmentConsent=True)
    old_payload = dict(schemaVersion=legacy.VERSION, assessmentId=str(uuid.uuid4()), answers=old_answers, profile=old_profile)
    assert post(old_payload)[0] == 422
    old_id, old_answers, old_profile = legacy.validate(old_payload)
    old_date = datetime(2026, 1, 1, tzinfo=timezone.utc)
    old_report = legacy.report_input(old_answers, old_profile, old_date)
    assert old_report["polarizationMental"][0]["value"] == 3 and old_report["polarizationEmotional"][2]["value"] == 6
    signed_owner = hashlib.sha256(cookie.split("=")[1].encode()).hexdigest()
    legacy_row = (signed_owner,old_id,legacy.VERSION,old_date.isoformat(),server.stable_json(old_answers),
                  server.stable_json(old_profile),server.stable_json(old_report))
    with sqlite3.connect(db) as connection:
        connection.execute("insert into assessments(owner_id,assessment_id,schema_version,received_at,answers_json,profile_json,report_input_json) values (?,?,?,?,?,?,?)", legacy_row)
    assert post(old_payload) == (200, {"status":"saved", "assessmentId":old_id, "schemaVersion":"nsha-v1", "questionCount":32})
    stage_path = "/api/assessments/" + old_id + "/stage"
    assert get(stage_path, dict(owner_session, Cookie=other_cookie))[0] == 404
    assert get(stage_path)[0] == 403
    stage = json.loads(get(stage_path, owner_session)[2])
    assert stage["overallCapacity"] == server.stage_display(6)
    assert stage["overallCapacity"]["choiceLabel"].startswith("Thriving:")
    assert stage["schemaVersion"] == "nsha-v1"
    assert stage["dateCompleted"] == "2026-01-01" and stage["programContext"] is None
    assert stage["surveyVersion"] == "NSHA v1 · original 32-question form"
    assert "answers" not in stage and "polarity" not in stage
    collision = dict(payload, assessmentId=old_id)
    assert post(collision)[0] == 409
    app.shutdown()
    app.server_close()
    thread.join(2)
    server.initialize(db)
    with sqlite3.connect(db) as connection:
        assert connection.execute("select count(*) from assessments").fetchone()[0] == 5
        assert connection.execute("select owner_id,assessment_id,schema_version,received_at,answers_json,profile_json,report_input_json,program_context from assessments where schema_version='nsha-v1'").fetchone() == legacy_row + (None,)
    print("Passed: both program contexts with identical health data, separate receipts, wrong-tier ID reuse, unknown enums, untagged legacy retries, additive DB migration and intact historical report/assessment payloads.")


with tempfile.TemporaryDirectory() as folder:
    run(Path(folder))
