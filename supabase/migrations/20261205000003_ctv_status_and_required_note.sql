begin;

alter table booking_private.bookings drop constraint bookings_status_check;
alter table booking_private.bookings add constraint bookings_status_check
    check (status in ('new', 'confirmed', 'cancelled', 'false', 'result_ready'));

create table booking_private.booking_status_events (
    id bigint generated always as identity primary key,
    booking_id text not null references booking_private.bookings (id),
    previous_status text not null,
    status text not null,
    handled_by text references booking_private.accounts (code),
    changed_at timestamptz not null,
    cancel_reason text
);
create index booking_status_events_by_booking on booking_private.booking_status_events (booking_id, id);
alter table booking_private.booking_status_events enable row level security;

insert into booking_private.booking_status_events
    (booking_id, previous_status, status, handled_by, changed_at, cancel_reason)
select id, 'new', status, handled_by, handled_at, cancel_reason
from booking_private.bookings
where handled_at is not null;

create function booking_private.log_status_change()
returns trigger language plpgsql set search_path = '' as $$
begin
    insert into booking_private.booking_status_events
        (booking_id, previous_status, status, handled_by, changed_at, cancel_reason)
    values (new.id, old.status, new.status, new.handled_by, new.handled_at, new.cancel_reason);
    return new;
end;
$$;

create trigger booking_status_changed
after update of status on booking_private.bookings
for each row when (old.status is distinct from new.status)
execute function booking_private.log_status_change();

create function booking_private.require_new_booking_note()
returns trigger language plpgsql set search_path = '' as $$
begin
    if coalesce(new.note, '') !~ '[^[:space:]]' then
        raise exception 'Booking note required' using errcode = '22023';
    end if;
    return new;
end;
$$;

create trigger booking_note_required
before insert on booking_private.bookings
for each row execute function booking_private.require_new_booking_note();

create function booking_private.history(p_id text)
returns jsonb language sql stable set search_path = '' as $$
    select coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
        'previousStatus', previous_status, 'status', status, 'handledAt', changed_at,
        'cancelReason', cancel_reason
    )) order by id), '[]'::jsonb)
    from booking_private.booking_status_events where booking_id = p_id;
$$;

create or replace function booking_private.payload(
    b booking_private.bookings, s booking_private.slots
) returns jsonb language sql stable set search_path = '' as $$
    select jsonb_strip_nulls(jsonb_build_object(
        'id', b.id, 'date', s.service_date, 'start', s.start_minute, 'end', s.end_minute,
        'duration', s.end_minute - s.start_minute, 'student', b.student, 'phone', b.phone,
        'note', b.note, 'program', b.program, 'teacher', b.teacher, 'status', b.status,
        'createdAt', b.created_at, 'handledAt', b.handled_at, 'cancelReason', b.cancel_reason,
        'statusHistory', booking_private.history(b.id)
    ));
$$;

create or replace function public.booking_update_status(p_actor text, p_id text, p_status text, p_reason text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    s booking_private.slots;
    b booking_private.bookings;
begin
    if not exists (select 1 from booking_private.accounts where code = p_actor and role = 'operations') then
        raise exception 'Operations account required' using errcode = '42501';
    end if;
    if p_status is null or p_status not in ('confirmed', 'cancelled', 'false', 'result_ready') or
       (p_status = 'cancelled' and (coalesce(p_reason, '') !~ '[^[:space:]]' or char_length(trim(p_reason)) > 500)) then
        raise exception 'Invalid status or cancellation reason' using errcode = '22023';
    end if;
    select sl.* into s from booking_private.slots as sl
    where sl.id = (select slot_id from booking_private.bookings where id = p_id)
    for update;
    if not found then
        return null;
    end if;
    select * into b from booking_private.bookings where id = p_id;
    if not found then
        return null;
    end if;
    if b.status = p_status then
        return booking_private.payload(b, s);
    end if;
    if b.status = 'cancelled' and
       (s.service_date + make_interval(mins => s.start_minute)) at time zone 'Asia/Ho_Chi_Minh' > clock_timestamp() and
       booking_private.remaining(s) = 0 then
        raise exception 'Booking slot is full' using errcode = 'P4001';
    end if;
    update booking_private.bookings
    set status = p_status, handled_by = p_actor, handled_at = clock_timestamp(),
        cancel_reason = case when p_status = 'cancelled' then trim(p_reason) end
    where id = p_id
    returning * into b;
    return booking_private.payload(b, s);
end;
$$;

create or replace view booking_private.booking_history
with (security_invoker = true) as
select b.id as booking_id,
       b.student,
       b.phone,
       b.note,
       b.program,
       b.teacher,
       s.service_date as interview_date,
       (time '00:00' + make_interval(mins => s.start_minute)) as interview_start,
       (time '00:00' + make_interval(mins => s.end_minute)) as interview_end,
       b.status,
       b.created_at at time zone 'Asia/Ho_Chi_Minh' as booked_at_vn,
       b.handled_at at time zone 'Asia/Ho_Chi_Minh' as handled_at_vn,
       events.confirmed_at at time zone 'Asia/Ho_Chi_Minh' as confirmed_at_vn,
       events.cancelled_at at time zone 'Asia/Ho_Chi_Minh' as cancelled_at_vn,
       events.marked_false_at at time zone 'Asia/Ho_Chi_Minh' as marked_false_at_vn,
       b.cancel_reason,
       events.result_ready_at at time zone 'Asia/Ho_Chi_Minh' as result_ready_at_vn,
       booking_private.history(b.id) as status_history
from booking_private.bookings b
join booking_private.slots s on s.id = b.slot_id
left join lateral (
    select max(changed_at) filter (where status = 'confirmed') as confirmed_at,
           max(changed_at) filter (where status = 'cancelled') as cancelled_at,
           max(changed_at) filter (where status = 'false') as marked_false_at,
           max(changed_at) filter (where status = 'result_ready') as result_ready_at
    from booking_private.booking_status_events where booking_id = b.id
) as events on true;

notify pgrst, 'reload schema';
commit;
