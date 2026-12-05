begin;

create table booking_private.teacher_assignment_events (
    id bigint generated always as identity primary key,
    booking_id text not null references booking_private.bookings(id),
    actor_code text references booking_private.accounts(code),
    changed_at timestamptz not null default clock_timestamp(),
    action text not null check (action in ('assigned', 'reassigned', 'unassigned', 'cancelled')),
    previous_teacher_code text,
    previous_teacher_name text,
    teacher_code text,
    teacher_name text,
    check (previous_teacher_code is distinct from teacher_code)
);
alter table booking_private.teacher_assignment_events enable row level security;
create index booking_teacher_assignment_events_by_booking
    on booking_private.teacher_assignment_events (booking_id, id desc);

create function booking_private.log_teacher_assignment(
    p_id text, p_slot bigint, p_actor text, p_previous text, p_teacher text, p_cancelled boolean
)
returns void language sql volatile set search_path = '' as $$
    insert into booking_private.teacher_assignment_events (
        booking_id, actor_code, action, previous_teacher_code, previous_teacher_name, teacher_code, teacher_name
    )
    select p_id, p_actor,
           case when p_cancelled then 'cancelled'
                when p_previous is null then 'assigned'
                when p_teacher is null then 'unassigned'
                else 'reassigned' end,
           p_previous, before_teacher.teacher_name, p_teacher, after_teacher.teacher_name
    from (select 1) as event
    left join booking_private.slot_teachers as before_teacher
        on before_teacher.slot_id = p_slot and before_teacher.teacher_code = p_previous
    left join booking_private.slot_teachers as after_teacher
        on after_teacher.slot_id = p_slot and after_teacher.teacher_code = p_teacher
    where p_previous is distinct from p_teacher;
$$;

create function booking_private.teacher_assignment_history(p_id text)
returns jsonb language sql stable set search_path = '' as $$
    select coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
        'action', action, 'previousTeacher', previous_teacher_name,
        'teacher', teacher_name, 'changedAt', changed_at
    )) order by id desc), '[]'::jsonb)
    from booking_private.teacher_assignment_events where booking_id = p_id;
$$;

create or replace function booking_private.clear_cancelled_assignment()
returns trigger language plpgsql set search_path = '' as $$
begin
    if new.status = 'cancelled' then
        perform booking_private.log_teacher_assignment(
            old.id, old.slot_id, new.handled_by, old.assigned_teacher_code, null, true
        );
        new.assigned_teacher_code := null;
    end if;
    return new;
end;
$$;

create or replace function public.booking_assignment_options(p_actor text, p_id text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    b booking_private.bookings;
    s booking_private.slots;
begin
    if not exists (select 1 from booking_private.accounts where code = p_actor and role = 'operations') then
        raise exception 'Operations account required' using errcode = '42501';
    end if;
    select * into b from booking_private.bookings where id = p_id;
    if not found then return null; end if;
    select * into s from booking_private.slots where id = b.slot_id;
    return jsonb_build_object(
        'cancelled', b.status = 'cancelled',
        'assignedCode', b.assigned_teacher_code,
        'history', booking_private.teacher_assignment_history(b.id),
        'teachers', coalesce((
            select jsonb_agg(jsonb_build_object(
                'code', t.teacher_code, 'name', t.teacher_name,
                'available', not booking_private.teacher_is_busy(t.teacher_code, b.id, s)
            ) order by t.teacher_name, t.teacher_code)
            from booking_private.slot_teachers as t where t.slot_id = s.id
        ), '[]'::jsonb)
    );
end;
$$;

create or replace function public.booking_assign_teacher(p_actor text, p_id text, p_teacher text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    b booking_private.bookings;
    s booking_private.slots;
    teacher_name text;
begin
    if not exists (select 1 from booking_private.accounts where code = p_actor and role = 'operations') then
        raise exception 'Operations account required' using errcode = '42501';
    end if;

    select * into b from booking_private.bookings where id = p_id for update;
    if not found then return null; end if;
    if b.status = 'cancelled' then
        raise exception 'Booking is cancelled' using errcode = 'P4003';
    end if;

    if p_teacher is not null then
        select t.teacher_name into teacher_name from booking_private.slot_teachers as t
        where t.slot_id = b.slot_id and t.teacher_code = p_teacher;
        if not found then
            raise exception 'Teacher is not registered for the slot' using errcode = 'P4004';
        end if;

        select * into s from booking_private.slots where id = b.slot_id;
        -- Serialize assignments even when the booking slot IDs differ.
        perform pg_advisory_xact_lock(hashtextextended(
            'booking-teacher:' || s.service_date::text || ':' || p_teacher, 0
        ));
        if booking_private.teacher_is_busy(p_teacher, b.id, s) then
            raise exception 'Teacher is already assigned during this time' using errcode = 'P4002';
        end if;
    end if;

    if b.assigned_teacher_code is distinct from p_teacher then
        update booking_private.bookings set assigned_teacher_code = p_teacher where id = b.id;
        perform booking_private.log_teacher_assignment(
            b.id, b.slot_id, p_actor, b.assigned_teacher_code, p_teacher, false
        );
    end if;
    return jsonb_build_object('assignedTeacher',
        case when p_teacher is not null then jsonb_build_object('code', p_teacher, 'name', teacher_name) end);
end;
$$;

notify pgrst, 'reload schema';
commit;
