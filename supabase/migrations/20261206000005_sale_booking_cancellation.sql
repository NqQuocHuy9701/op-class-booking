begin;

create function public.booking_cancel_sale(p_actor text, p_id text, p_reason text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    s booking_private.slots;
    b booking_private.bookings;
begin
    if not exists (select from booking_private.accounts where code = p_actor and role = 'sale') then
        raise exception 'Sale account required' using errcode = '42501';
    end if;
    if coalesce(p_reason, '') !~ '[^[:space:]]' or char_length(trim(p_reason)) > 500 then
        raise exception 'Invalid cancellation reason' using errcode = '22023';
    end if;

    -- Use the same slot-first order as CTV status changes and capacity checks.
    select sl.* into s from booking_private.slots as sl
    join booking_private.bookings as owned on owned.slot_id = sl.id
    where owned.id = p_id and owned.owner_code = p_actor
    for update of sl;
    if not found then return null; end if;

    select * into b from booking_private.bookings
    where id = p_id and owner_code = p_actor for update;
    if not found then return null; end if;
    if b.status <> 'cancelled' then
        update booking_private.bookings
        set status = 'cancelled', cancel_reason = trim(p_reason),
            handled_by = p_actor, handled_at = clock_timestamp()
        where id = b.id returning * into b;
    end if;
    return booking_private.payload(b, s);
end;
$$;

revoke all on function public.booking_cancel_sale(text, text, text) from public, anon, authenticated;
grant execute on function public.booking_cancel_sale(text, text, text) to service_role;

create function booking_private.history(p_id text, p_audit boolean)
returns jsonb language sql stable set search_path = '' as $$
    select coalesce(jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
        'previousStatus', e.previous_status, 'status', e.status, 'handledAt', e.changed_at,
        'cancelReason', e.cancel_reason, 'actorRole', case when p_audit then a.role end
    )) order by e.id), '[]'::jsonb)
    from booking_private.booking_status_events as e
    left join booking_private.accounts as a on p_audit and a.code = e.handled_by
    where e.booking_id = p_id;
$$;

create or replace function booking_private.history(p_id text)
returns jsonb language sql stable set search_path = '' as $$
    select booking_private.history(p_id, false);
$$;

create function booking_private.payload(
    b booking_private.bookings, s booking_private.slots, p_audit boolean
) returns jsonb language sql stable set search_path = '' as $$
    select jsonb_strip_nulls(jsonb_build_object(
        'id', b.id, 'date', s.service_date, 'start', s.start_minute, 'end', s.end_minute,
        'duration', s.end_minute - s.start_minute, 'student', b.student, 'phone', b.phone,
        'note', b.note, 'program', b.program, 'teacher', b.teacher, 'status', b.status,
        'createdAt', b.created_at, 'handledAt', b.handled_at, 'cancelReason', b.cancel_reason,
        'statusHistory', booking_private.history(b.id, p_audit), 'teacherResult', b.teacher_result
    ));
$$;

create or replace function booking_private.payload(
    b booking_private.bookings, s booking_private.slots
) returns jsonb language sql stable set search_path = '' as $$
    select booking_private.payload(b, s, false);
$$;

create or replace function public.booking_list(p_actor text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    actor booking_private.accounts;
begin
    select * into actor from booking_private.accounts where code = p_actor;
    if not found then
        raise exception 'Booking account required' using errcode = '42501';
    end if;

    if actor.role = 'teacher' then
        return coalesce((
            select jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
                'id', b.id, 'date', s.service_date, 'start', s.start_minute, 'end', s.end_minute,
                'student', b.student, 'program', b.program, 'note', b.note, 'status', b.status,
                'teacherResult', b.teacher_result
            )) order by b.created_at, b.id)
            from booking_private.bookings as b
            join booking_private.slots as s on s.id = b.slot_id
            where b.status <> 'cancelled' and lower(b.assigned_teacher_code) = actor.teacher_identity
        ), '[]'::jsonb);
    end if;

    return coalesce((
        select jsonb_agg(
            booking_private.payload(b, s, actor.role = 'operations') ||
            case when t.teacher_code is not null then
                jsonb_build_object('assignedTeacher', jsonb_build_object('code', t.teacher_code, 'name', t.teacher_name))
            else '{}'::jsonb end order by b.created_at, b.id
        )
        from booking_private.bookings as b
        join booking_private.slots as s on s.id = b.slot_id
        left join booking_private.slot_teachers as t
          on actor.role = 'operations' and t.slot_id = b.slot_id and t.teacher_code = b.assigned_teacher_code
        where actor.role = 'operations' or b.owner_code = p_actor
    ), '[]'::jsonb);
end;
$$;

notify pgrst, 'reload schema';
commit;
