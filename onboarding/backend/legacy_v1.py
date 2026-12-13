"""Historical questionnaire decoder. Only previously saved v1 receipts can be retried."""
import json
from pathlib import Path
import re
from uuid import UUID

HERE = Path(__file__).resolve().parent
VERSION = "nsha-v1"
CONTRACT = json.loads((HERE / "nsha-v1.json").read_text())
PROFILE_KEYS = {"firstName", "lastName", "email", "age", "illnessLength", "assessmentConsent"}


class Invalid(ValueError):
    pass


def validate(data):
    required = {"assessmentId", "schemaVersion", "answers", "profile"}
    if type(data) is not dict or set(data) != required or data["schemaVersion"] != VERSION:
        raise Invalid("Invalid envelope")
    identifier = data["assessmentId"]
    if not isinstance(identifier, str):
        raise Invalid("Missing identifier")
    try:
        parsed = UUID(identifier)
    except ValueError as exc:
        raise Invalid("Invalid identifier") from exc
    if parsed.version != 4 or str(parsed) != identifier:
        raise Invalid("Invalid identifier")
    raw = data["answers"]
    if type(raw) is not dict or set(raw) != set(CONTRACT):
        raise Invalid("Incomplete assessment")
    answers = {}
    for key, field in CONTRACT.items():
        value = raw[key]
        options = field["options"]
        if field.get("multi"):
            if not isinstance(value, list) or any(type(item) is not str or item not in options for item in value):
                raise Invalid("Invalid symptom")
            if len(set(value)) != len(value):
                raise Invalid("Duplicate symptom")
            answers[key] = [option for option in options if option in value]
        elif field.get("shortTitle"):
            if type(value) not in (int, str) or str(value) not in options:
                raise Invalid("Invalid scale")
            answers[key] = int(value)
        else:
            if type(value) is not str or value not in options:
                raise Invalid("Invalid option")
            answers[key] = value
    raw_profile = data["profile"]
    if type(raw_profile) is not dict or set(raw_profile) != PROFILE_KEYS:
        raise Invalid("Incomplete profile")
    if raw_profile["assessmentConsent"] is not True:
        raise Invalid("Permission required")
    age = raw_profile["age"]
    if type(age) is not int or not 0 <= age <= 125:
        raise Invalid("Invalid age")
    profile = {"age": age, "assessmentConsent": True}
    for field in ["firstName", "lastName", "email", "illnessLength"]:
        value = raw_profile[field]
        limit = 254 if field == "email" else 100
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
            raise Invalid("Invalid profile field")
        profile[field] = value.strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", profile["email"]):
        raise Invalid("Invalid email")
    return identifier, answers, profile


def report_input(answers, profile, timestamp):
    """Reconstruct the source assessment's inputs. Source scores are not generated scores."""
    basic = {key: value for key, value in profile.items() if key != "assessmentConsent"}
    basic.update(date=timestamp.strftime("%m/%d/%Y"), age=str(profile["age"]))
    report = {"basicInfo": basic, "beforeYouBegin": None, "symptoms": []}
    for key, question in CONTRACT.items():
        group = question["group"]
        value = answers[key]
        if question.get("multi"):
            report["symptoms"].extend({"title": title} for title in value)
        elif question.get("shortTitle"):
            report.setdefault(group, []).append({
                "id": question["sourceId"], "title": question["shortTitle"], "value": value
            })
        elif key == "activityLevel":
            index = question["options"].index(value)
            report[key] = {"id": question["optionValues"][index], "title": value}
        elif group.startswith("polarization"):
            index = question["options"].index(value)
            report.setdefault(group, []).append({
                "id": question["sourceId"], "title": value, "value": question["optionValues"][index]
            })
        else:
            report[key] = {"text": value}
    return report
