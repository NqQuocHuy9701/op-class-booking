begin;

create schema booking_private;
revoke all on schema booking_private from public, anon, authenticated;

create table booking_private.accounts (
    code text primary key check (code ~ '^[0-9a-f]{64}$'),
    role text not null check (role in ('sale', 'operations')),
    is_admin boolean not null default false check (not is_admin or role = 'operations')
);
create unique index booking_one_admin on booking_private.accounts (is_admin) where is_admin;

create table booking_private.slots (
    id bigint generated always as identity primary key,
    service_date date not null,
    start_minute integer not null,
    end_minute integer not null,
    registered integer not null check (registered >= 0),
    reserved integer not null default 1 check (reserved >= 0),
    unique (service_date, start_minute, end_minute),
    check (0 <= start_minute and start_minute < end_minute and end_minute < 1440)
);

create table booking_private.bookings (
    id text primary key,
    slot_id bigint not null references booking_private.slots (id),
    owner_code text not null references booking_private.accounts (code),
    student text not null check (char_length(trim(student)) between 1 and 100),
    phone text not null check (phone ~ '^(0|[+]84)[0-9]{9}$'),
    note text not null default '' check (char_length(note) <= 500),
    program text not null,
    teacher text not null,
    status text not null default 'new' check (status in ('new', 'confirmed', 'cancelled', 'false')),
    cancel_reason text check (cancel_reason is null or char_length(trim(cancel_reason)) between 1 and 500),
    handled_by text references booking_private.accounts (code),
    created_at timestamptz not null default now(),
    handled_at timestamptz,
    check ((status = 'cancelled') = (cancel_reason is not null)),
    check ((status = 'new') = (handled_by is null and handled_at is null))
);
create index booking_active_by_slot on booking_private.bookings (slot_id) where status <> 'cancelled';
create index booking_by_owner on booking_private.bookings (owner_code, created_at);

alter table booking_private.accounts enable row level security;
alter table booking_private.slots enable row level security;
alter table booking_private.bookings enable row level security;

create function booking_private.payload(
    b booking_private.bookings, s booking_private.slots
) returns jsonb language sql stable set search_path = '' as $$
    select jsonb_strip_nulls(jsonb_build_object(
        'id', b.id, 'date', s.service_date, 'start', s.start_minute, 'end', s.end_minute,
        'duration', s.end_minute - s.start_minute, 'student', b.student, 'phone', b.phone,
        'note', b.note, 'program', b.program, 'teacher', b.teacher, 'status', b.status,
        'cancelReason', b.cancel_reason
    ));
$$;

create function booking_private.remaining(s booking_private.slots)
returns integer language sql volatile set search_path = '' as $$
    select greatest(0, s.registered - s.reserved - count(*)::integer)
    from booking_private.bookings as b
    where b.slot_id = s.id and b.status <> 'cancelled';
$$;

create function public.booking_init_admin(p_code text)
returns void language plpgsql security definer set search_path = '' as $$
begin
    insert into booking_private.accounts (code, role) values (p_code, 'operations')
    on conflict (code) do nothing;
    if not exists (select 1 from booking_private.accounts where code = p_code and role = 'operations') then
        raise exception 'Administrator Namecode belongs to a Sale account' using errcode = '23505';
    end if;
    update booking_private.accounts set is_admin = false where is_admin and code <> p_code;
    update booking_private.accounts set is_admin = true where code = p_code and not is_admin;
end;
$$;

create function public.booking_login(p_code text, p_role text)
returns boolean language plpgsql security definer set search_path = '' as $$
begin
    if p_role = 'sale' then
        insert into booking_private.accounts (code, role) values (p_code, 'sale')
        on conflict (code) do nothing;
    end if;
    return exists (select 1 from booking_private.accounts where code = p_code and role = p_role);
end;
$$;

create function public.booking_issue_code(p_admin text, p_code text)
returns boolean language plpgsql security definer set search_path = '' as $$
begin
    if not exists (select 1 from booking_private.accounts where code = p_admin and is_admin) then
        raise exception 'Operations administrator required' using errcode = '42501';
    end if;
    insert into booking_private.accounts (code, role) values (p_code, 'operations')
    on conflict (code) do nothing;
    return found;
end;
$$;

create function public.booking_import_slots(p_slots jsonb)
returns integer language plpgsql security definer set search_path = '' as $$
declare
    imported integer;
begin
    insert into booking_private.slots (service_date, start_minute, end_minute, registered)
    select r.date, r.start, r."end", r.registered
    from jsonb_to_recordset(p_slots) as r(date date, start integer, "end" integer, registered integer)
    on conflict (service_date, start_minute, end_minute)
    do update set registered = excluded.registered;
    get diagnostics imported = row_count;
    return imported;
end;
$$;

create function public.booking_list_slots(p_actor text)
returns jsonb language plpgsql security definer set search_path = '' as $$
begin
    if not exists (select 1 from booking_private.accounts where code = p_actor and role = 'sale') then
        raise exception 'Sale account required' using errcode = '42501';
    end if;
    return coalesce((
        select jsonb_agg(jsonb_build_object(
            'date', s.service_date, 'start', s.start_minute, 'end', s.end_minute,
            'registered', s.registered,
            'remaining', case
                when (s.service_date + make_interval(mins => s.start_minute))
                     at time zone 'Asia/Ho_Chi_Minh' > statement_timestamp()
                then booking_private.remaining(s) else 0 end
        ) order by s.service_date, s.start_minute, s.end_minute)
        from booking_private.slots as s
        where s.service_date >= (statement_timestamp() at time zone 'Asia/Ho_Chi_Minh')::date
    ), '[]'::jsonb);
end;
$$;

create function public.booking_list(p_actor text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    actor_role text;
begin
    select role into actor_role from booking_private.accounts where code = p_actor;
    if actor_role is null then
        raise exception 'Booking account required' using errcode = '42501';
    end if;
    return coalesce((
        select jsonb_agg(booking_private.payload(b, s) order by b.created_at, b.id)
        from booking_private.bookings as b
        join booking_private.slots as s on s.id = b.slot_id
        where actor_role = 'operations' or b.owner_code = p_actor
    ), '[]'::jsonb);
end;
$$;

create function public.booking_create(p_actor text, p_booking jsonb)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    s booking_private.slots;
    b booking_private.bookings;
begin
    if not exists (select 1 from booking_private.accounts where code = p_actor and role = 'sale') then
        raise exception 'Sale account required' using errcode = '42501';
    end if;
    select * into s from booking_private.slots
    where (service_date, start_minute, end_minute) =
          ((p_booking->>'date')::date, (p_booking->>'start')::integer, (p_booking->>'end')::integer)
    for update;
    if not found or (s.service_date + make_interval(mins => s.start_minute))
                    at time zone 'Asia/Ho_Chi_Minh' <= clock_timestamp()
                 or booking_private.remaining(s) = 0 then
        return null;
    end if;
    insert into booking_private.bookings (id, slot_id, owner_code, student, phone, note, program, teacher)
    values (p_booking->>'id', s.id, p_actor, p_booking->>'student', p_booking->>'phone',
            p_booking->>'note', p_booking->>'program', p_booking->>'teacher')
    returning * into b;
    return booking_private.payload(b, s);
end;
$$;

create function public.booking_update_status(p_actor text, p_id text, p_status text, p_reason text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    s booking_private.slots;
    b booking_private.bookings;
begin
    if not exists (select 1 from booking_private.accounts where code = p_actor and role = 'operations') then
        raise exception 'Operations account required' using errcode = '42501';
    end if;
    if p_status is null or p_status not in ('confirmed', 'cancelled', 'false') or
       (p_status = 'cancelled' and coalesce(char_length(trim(p_reason)), 0) not between 1 and 500) then
        raise exception 'Invalid status or cancellation reason' using errcode = '22023';
    end if;
    select sl.* into s from booking_private.slots as sl
    where sl.id = (select slot_id from booking_private.bookings where id = p_id)
    for update;
    if not found then
        return null;
    end if;
    update booking_private.bookings
    set status = p_status, handled_by = p_actor, handled_at = clock_timestamp(),
        cancel_reason = case when p_status = 'cancelled' then trim(p_reason) end
    where id = p_id and status = 'new'
    returning * into b;
    if not found then
        return null;
    end if;
    return booking_private.payload(b, s);
end;
$$;

revoke all on function
    public.booking_init_admin(text), public.booking_login(text, text), public.booking_issue_code(text, text),
    public.booking_import_slots(jsonb), public.booking_list_slots(text), public.booking_list(text),
    public.booking_create(text, jsonb), public.booking_update_status(text, text, text, text)
from public, anon, authenticated;
grant execute on function
    public.booking_init_admin(text), public.booking_login(text, text), public.booking_issue_code(text, text),
    public.booking_import_slots(jsonb), public.booking_list_slots(text), public.booking_list(text),
    public.booking_create(text, jsonb), public.booking_update_status(text, text, text, text)
to service_role;

notify pgrst, 'reload schema';
commit;
