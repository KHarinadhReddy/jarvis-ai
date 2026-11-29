-- J.A.R.V.I.S. free call assistant schema for Supabase Free.
-- Run in Supabase SQL Editor. The anon key must NOT be used by the backend or agent.
-- Only the service-role key is allowed; RLS is enabled with no public policies.

create extension if not exists pgcrypto;

create table if not exists public.call_rules (
    owner_id text primary key,
    screening_enabled boolean not null default false,
    language text not null default 'auto',
    greeting text not null default '',
    voice_greeting_te text not null default '',
    unknown_policy text not null default 'screen_and_take_message',
    approved_action text not null default 'announce_and_connect_app',
    max_duration_seconds integer not null default 600,
    updated_at bigint not null default 0
);

create table if not exists public.call_contacts (
    id text primary key,
    owner_id text not null,
    name text not null,
    phone text not null default '',
    relation text not null default '',
    approved boolean not null default true,
    notes text not null default '',
    created_at bigint not null default 0,
    updated_at bigint not null default 0
);
create index if not exists call_contacts_owner_name_idx
    on public.call_contacts (owner_id, lower(name));

create table if not exists public.calls (
    id text primary key,
    owner_id text not null,
    room_name text not null default '',
    mode text not null default 'app',
    status text not null default 'starting',
    direction text not null default 'outbound',
    contact_id text,
    contact_name text not null default '',
    subject text not null default '',
    language text not null default 'auto',
    started_at bigint not null default 0,
    ended_at bigint,
    duration_seconds integer not null default 0,
    transcript jsonb not null default '[]'::jsonb,
    decisions jsonb not null default '[]'::jsonb,
    metadata jsonb not null default '{}'::jsonb
);
create index if not exists calls_owner_started_idx
    on public.calls (owner_id, started_at desc);
create index if not exists calls_room_idx
    on public.calls (room_name);

create table if not exists public.call_events (
    id text primary key,
    call_id text not null,
    owner_id text not null,
    type text not null,
    role text not null default '',
    text text not null default '',
    data jsonb not null default '{}'::jsonb,
    created_at bigint not null default 0
);
create index if not exists call_events_call_created_idx
    on public.call_events (call_id, created_at);

alter table public.call_rules enable row level security;
alter table public.call_contacts enable row level security;
alter table public.calls enable row level security;
alter table public.call_events enable row level security;

-- No anon/authenticated policies are created. The service-role key bypasses RLS
-- and stays on the FastAPI backend and the LiveKit agent worker only.
