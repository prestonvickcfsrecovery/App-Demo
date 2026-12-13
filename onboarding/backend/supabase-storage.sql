-- Staging design for the trusted application backend. No browser RPC or public data endpoint.
-- Apply only after wiring authenticated identity and the complete server validator.
begin;

create schema if not exists thriver_private;

create table thriver_private.assessment_submissions (
    owner_id uuid not null references auth.users(id) on delete cascade,
    assessment_id uuid not null,
    received_at timestamptz not null default now(),
    schema_version text not null check (schema_version in ('nsha-v1', 'nsha-draft-2026-10-15')),
    program_context text check (program_context in ('shared', 'recovery-academy-platinum', 'academy', 'school', 'companion')),
    consent_text_version text not null,
    -- The trusted backend verifies both editions and affirmative choices on new writes.
    -- Historical imports preserve the original evidence and do not imply later agreement.
    terms_version text,
    privacy_version text,
    check ((terms_version is null) = (privacy_version is null)),
    answers jsonb not null check (jsonb_typeof(answers) = 'object'),
    profile jsonb not null check (
        jsonb_typeof(profile) = 'object' and
        profile @> '{"assessmentConsent": true}'::jsonb
    ),
    report_input jsonb not null check (jsonb_typeof(report_input) = 'object'),
    primary key (owner_id, assessment_id)
);

-- The normal published Data API does not expose this schema. Keep it that way.
-- The server role performs validation, identity binding and per-owner reads.
alter table thriver_private.assessment_submissions enable row level security;
revoke all on schema thriver_private from public, anon, authenticated;
revoke all on table thriver_private.assessment_submissions from public, anon, authenticated;
grant usage on schema thriver_private to service_role;
grant insert, select on table thriver_private.assessment_submissions to service_role;

commit;
