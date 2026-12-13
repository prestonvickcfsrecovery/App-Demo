"""Input contract for the October 15 team-review draft."""
import json
from pathlib import Path
import re
from uuid import UUID

VERSION = "nsha-draft-2026-10-15"
SURVEY_VERSION = "NSHA v1 · preview"
PREVIOUS_SURVEY_VERSION = "NSHA · November 10 draft"
CONTRACT = json.loads((Path(__file__).parent / (VERSION + ".json")).read_text())
STAGE_COLORS = ("Red", "Orange", "Low yellow", "Mid yellow", "High yellow", "Green")
EMOTIONAL_COACH_LABELS = (
    "Emotional Processing", "Symptom Response", "Flexibility with Change", "Rest Without Guilt",
    "Returning to Regulation", "Emotional Awareness and Expression", "Tolerating Uncertainty",
)
PROFILE_KEYS = {"firstName", "lastName", "email", "age", "illnessYears", "illnessMonths", "assessmentConsent"}


class Invalid(ValueError):
    pass


def integer_in(value, low, high):
    return type(value) is int and low <= value <= high


def text_field(value, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        raise Invalid("Invalid text")
    return value.strip()


def validate_profile(raw):
    if type(raw) is not dict or set(raw) != PROFILE_KEYS or raw["assessmentConsent"] is not True:
        raise Invalid("Invalid profile or permission")
    years, months = raw["illnessYears"], raw["illnessMonths"]
    if years != "50+" and not integer_in(years, 0, 49):
        raise Invalid("Invalid years")
    if not integer_in(months, 0, 11) or not integer_in(raw["age"], 0, 125):
        raise Invalid("Invalid months or age")
    profile = dict(raw)
    for key in ("firstName", "lastName"):
        profile[key] = text_field(profile[key], 100)
    profile["email"] = text_field(profile["email"], 254)
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", profile["email"]):
        raise Invalid("Invalid email")
    return profile


def answer_value(field, raw):
    category = field["category"]
    if category == "text":
        return text_field(raw, field["maxLength"])
    options = field["options"]
    if category == "symptoms":
        if not isinstance(raw, list) or any(type(item) is not str or item not in options for item in raw):
            raise Invalid("Invalid symptom list")
        if len(set(raw)) != len(raw):
            raise Invalid("Duplicate symptom")
        return [option for option in options if option in raw]
    if category == "capacity":
        if type(raw) not in (int, str) or str(raw) not in options:
            raise Invalid("Invalid capacity")
        return int(raw)
    if category in ("polarity", "overall"):
        if type(raw) is int and raw in field["optionValues"]:
            return raw
        if category == "polarity" and field["domain"] == "physical" and isinstance(raw, str):
            # Older clients may still submit the original label instead of its ordinal.
            raw = raw.replace(" \N{EM DASH} ", ". ")
        if type(raw) is str and raw in options:
            return field["optionValues"][options.index(raw)]
        raise Invalid("Invalid ordinal or choice")
    if type(raw) is not str or raw not in options:
        raise Invalid("Invalid choice")
    return raw


def validate(data):
    if type(data) is not dict or set(data) != {"assessmentId", "schemaVersion", "answers", "profile"}:
        raise Invalid("Invalid envelope")
    if data["schemaVersion"] != VERSION or type(data["assessmentId"]) is not str:
        raise Invalid("Invalid version or identifier")
    try:
        identifier = UUID(data["assessmentId"])
    except ValueError as exc:
        raise Invalid("Invalid identifier") from exc
    if identifier.version != 4 or str(identifier) != data["assessmentId"]:
        raise Invalid("Invalid identifier")
    raw = data["answers"]
    if type(raw) is not dict or set(raw) != set(CONTRACT):
        raise Invalid("Incomplete assessment")
    answers = {key: answer_value(field, raw[key]) for key, field in CONTRACT.items()}
    return str(identifier), answers, validate_profile(data["profile"])


def stage_display(ordinal):
    field = CONTRACT["activityLevel"]
    index = field["optionValues"].index(ordinal)
    return {"choiceOrdinal": ordinal, "choiceLabel": field["options"][index], "color": STAGE_COLORS[index]}


def report_input(answers, profile, timestamp, support_source=None, survey_version=SURVEY_VERSION):
    """Keep the raw answers alongside the summaries defined for this instrument."""
    report = {
        "schemaVersion": VERSION,
        "surveyVersion": survey_version,
        "dateCompleted": timestamp.date().isoformat(),
        "submittedAt": timestamp.isoformat(),
        "basicInfo": {key: value for key, value in profile.items() if key != "assessmentConsent"},
        "symptoms": {}, "capacities": {}, "polarity": {}, "preferences": {},
    }
    years = profile["illnessYears"]
    report["basicInfo"]["illnessDurationAtLeast"] = years == "50+"
    report["basicInfo"]["illnessDurationMonths"] = (50 if years == "50+" else years) * 12 + profile["illnessMonths"]
    for key, field in CONTRACT.items():
        category = field["category"]
        value = answers[key]
        if category == "text":
            report[key] = {"text": value}
            if key == "helpInRecovery":
                report[key]["source"] = support_source or "memberText"
        elif category == "choice":
            report["preferences"][key] = value
        elif category == "symptoms":
            report["symptoms"][field["domain"]] = value
        elif category == "capacity":
            item = {"key": key, "id": field["sourceId"], "question": field["title"], "value": value}
            if field["domain"] == "emotional":
                item["coachLabel"] = EMOTIONAL_COACH_LABELS[field["sourceId"] - 1]
            report["capacities"].setdefault(field["domain"], []).append(item)
        elif category in ("polarity", "overall"):
            index = field["optionValues"].index(value)
            choice = {"key": key, "question": field["title"], "choiceOrdinal": value, "choiceLabel": field["options"][index]}
            if category == "overall":
                report["overallCapacity"] = {**choice, **stage_display(value)}
            else:
                choice["id"] = field["sourceId"]
                report["polarity"].setdefault(field["domain"], []).append(choice)
    report["capacityAverages"] = {
        domain: sum(item["value"] for item in items) / len(items)
        for domain, items in report["capacities"].items()
    }
    report["polarityAverages"] = {
        domain: sum(item["choiceOrdinal"] for item in items) / len(items)
        for domain, items in report["polarity"].items()
    }
    return report
