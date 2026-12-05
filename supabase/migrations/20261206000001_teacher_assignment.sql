begin;

create table booking_private.slot_teachers (
    slot_id bigint not null references booking_private.slots (id),
    teacher_code text not null check (char_length(trim(teacher_code)) between 1 and 100),
    teacher_name text not null check (char_length(trim(teacher_name)) between 1 and 200),
    primary key (slot_id, teacher_code)
);
alter table booking_private.slot_teachers enable row level security;

alter table booking_private.bookings
    add column assigned_teacher_code text,
    add constraint booking_teacher_registered_for_slot
        foreign key (slot_id, assigned_teacher_code)
        references booking_private.slot_teachers (slot_id, teacher_code);
create index booking_by_assigned_teacher
    on booking_private.bookings (assigned_teacher_code) where assigned_teacher_code is not null;

create function booking_private.clear_cancelled_assignment()
returns trigger language plpgsql set search_path = '' as $$
begin
    if new.status = 'cancelled' then
        new.assigned_teacher_code := null;
    end if;
    return new;
end;
$$;
create trigger clear_cancelled_assignment
before update of status on booking_private.bookings
for each row execute function booking_private.clear_cancelled_assignment();

create function booking_private.teacher_is_busy(
    p_teacher text, p_booking_id text, p_slot booking_private.slots
)
returns boolean language sql volatile set search_path = '' as $$
    select exists (
        select 1
        from booking_private.bookings as other
        join booking_private.slots as s on s.id = other.slot_id
        where other.assigned_teacher_code = p_teacher
          and other.id <> p_booking_id
          and other.status <> 'cancelled'
          and s.service_date = p_slot.service_date
          and s.start_minute < p_slot.end_minute
          and s.end_minute > p_slot.start_minute
    );
$$;

create or replace function public.booking_list(p_actor text)
returns jsonb language plpgsql security definer set search_path = '' as $$
declare
    actor_role text;
begin
    select role into actor_role from booking_private.accounts where code = p_actor;
    if actor_role is null then
        raise exception 'Booking account required' using errcode = '42501';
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
          on actor_role = 'operations' and t.slot_id = b.slot_id and t.teacher_code = b.assigned_teacher_code
        where actor_role = 'operations' or b.owner_code = p_actor
    ), '[]'::jsonb);
end;
$$;

create function public.booking_assignment_options(p_actor text, p_id text)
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

create function public.booking_assign_teacher(p_actor text, p_id text, p_teacher text)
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

    update booking_private.bookings set assigned_teacher_code = p_teacher where id = b.id;
    return jsonb_build_object('assignedTeacher',
        case when p_teacher is not null then jsonb_build_object('code', p_teacher, 'name', teacher_name) end);
end;
$$;

revoke all on function public.booking_assignment_options(text, text),
    public.booking_assign_teacher(text, text, text) from public, anon, authenticated;
grant execute on function public.booking_assignment_options(text, text),
    public.booking_assign_teacher(text, text, text) to service_role;

notify pgrst, 'reload schema';
commit;
