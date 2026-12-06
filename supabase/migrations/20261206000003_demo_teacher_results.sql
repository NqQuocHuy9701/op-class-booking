begin;

alter table booking_private.accounts
    drop constraint accounts_role_check,
    add constraint accounts_role_check check (role in ('sale', 'operations', 'teacher')),
    add column teacher_identity text unique,
    add constraint accounts_teacher_identity_check
        check ((role = 'teacher') = (teacher_identity is not null));

alter table booking_private.bookings
    add column teacher_result jsonb,
    add column teacher_result_by text references booking_private.accounts(code);

create index booking_teacher_identity_roster
    on booking_private.slot_teachers (lower(teacher_code));
create index booking_teacher_identity_bookings
    on booking_private.bookings (lower(assigned_teacher_code)) where status <> 'cancelled';

create function public.booking_login_teacher(p_actor text, p_teacher text)
returns boolean language plpgsql security definer set search_path = '' as $$
begin
    if not exists (select 1 from booking_private.slot_teachers where lower(teacher_code) = p_teacher) then
        return false;
    end if;

    insert into booking_private.accounts(code, role, teacher_identity)
    values (p_actor, 'teacher', p_teacher)
    on conflict (code) do nothing;
    return exists (
        select 1 from booking_private.accounts
        where code = p_actor and role = 'teacher' and teacher_identity = p_teacher
    );
end;
$$;

create or replace function booking_private.payload(
    b booking_private.bookings, s booking_private.slots
) returns jsonb language sql stable set search_path = '' as $$
    select jsonb_strip_nulls(jsonb_build_object(
        'id', b.id, 'date', s.service_date, 'start', s.start_minute, 'end', s.end_minute,
        'duration', s.end_minute - s.start_minute, 'student', b.student, 'phone', b.phone,
        'note', b.note, 'program', b.program, 'teacher', b.teacher, 'status', b.status,
        'createdAt', b.created_at, 'handledAt', b.handled_at, 'cancelReason', b.cancel_reason,
        'statusHistory', booking_private.history(b.id), 'teacherResult', b.teacher_result
    ));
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
            booking_private.payload(b, s) ||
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

create function public.booking_submit_teacher_result(
    p_actor text, p_id text, p_result text, p_expected text
) returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    b booking_private.bookings;
    teacher_identity text;
    teacher_name text;
    submitted_at timestamptz;
    result jsonb;
begin
    select a.teacher_identity into teacher_identity from booking_private.accounts as a
    where a.code = p_actor and a.role = 'teacher';
    if not found then
        raise exception 'Teacher account required' using errcode = '42501';
    end if;
    if p_result is null or p_result !~ '[^[:space:]]' or char_length(p_result) > 1200 then
        raise exception 'Invalid result' using errcode = '22023';
    end if;

    select * into b from booking_private.bookings
    where id = p_id and status <> 'cancelled' and lower(assigned_teacher_code) = teacher_identity
    for update;
    if not found then return null; end if;

    if b.teacher_result_by = p_actor and b.teacher_result->>'text' = p_result and b.status = 'result_ready' then
        return jsonb_build_object('status', b.status, 'teacherResult', b.teacher_result);
    end if;
    if (b.teacher_result->>'submittedAt') is distinct from p_expected then
        raise exception 'Result has already changed' using errcode = 'P4005';
    end if;

    select t.teacher_name into strict teacher_name from booking_private.slot_teachers as t
    where t.slot_id = b.slot_id and t.teacher_code = b.assigned_teacher_code;
    submitted_at := clock_timestamp();
    result := jsonb_build_object('text', p_result, 'teacherName', teacher_name, 'submittedAt', submitted_at);

    update booking_private.bookings
    set teacher_result = result, teacher_result_by = p_actor,
        status = 'result_ready',
        handled_at = case when b.status = 'result_ready' then b.handled_at else submitted_at end,
        handled_by = case when b.status = 'result_ready' then b.handled_by else p_actor end
    where id = b.id;
    return jsonb_build_object('status', 'result_ready', 'teacherResult', result);
end;
$$;

revoke all on function public.booking_login_teacher(text, text),
    public.booking_submit_teacher_result(text, text, text, text) from public, anon, authenticated;
grant execute on function public.booking_login_teacher(text, text),
    public.booking_submit_teacher_result(text, text, text, text) to service_role;

notify pgrst, 'reload schema';
commit;
