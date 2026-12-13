# Neuro assessment backend

This folder holds the Python service that saves onboarding drafts and completed assessments and prepares the inputs for the member’s report. It runs against the screens one folder up. Miguel and Preston can edit both parts of the demo in this repository.

## Run the demo with saving enabled

From the repository root, run the following command with Python 3.8 or newer. It uses the Python standard library.

```sh
python3 onboarding/backend/server.py
```

Open the [local onboarding](http://127.0.0.1:8741/) or the [Platinum walkthrough](http://127.0.0.1:8741/?program=recovery-academy-platinum). Use fictional details. The server saves drafts and finished assessments on your computer in `local-data/assessments.sqlite3`. Git ignores that directory. The shared Vercel demo runs in browser preview mode.

## Where to edit

| File | Purpose |
| --- | --- |
| [server.py](server.py) | Handles saving, resuming, editing and reading assessments. Creates the local SQLite tables. |
| [draft_contract.py](draft_contract.py) and [current questionnaire](nsha-draft-2026-10-15.json) | Validate answers and prepare report inputs. When changing answer choices, also update the [onboarding questions](../questions.js). |
| [legacy_v1.py](legacy_v1.py) and [earlier questionnaire](nsha-v1.json) | Read assessments saved with the earlier questionnaire. |
| [supabase-storage.sql](supabase-storage.sql) | Proposed schema for a future hosted database. |
| [test_roundtrip.py](test_roundtrip.py) | Exercises the service with fictional records in a temporary database. |

## Test a change

```sh
python3 onboarding/backend/test_roundtrip.py
```

The server accepts drafts at `/api/assessment-drafts` and finished submissions at `/api/assessments`. The same browser session can reopen a saved record by ID. The [frontend submission code](../assessment.js) shows the request and receipt formats.
