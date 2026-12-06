begin;

alter table booking_private.accounts
    add column teacher_update_topic uuid not null default gen_random_uuid();

create function public.booking_teacher_update_topic(p_actor text)
returns text language sql stable security definer set search_path = '' as $$
    select 'teacher-assignments:' || teacher_update_topic::text
    from booking_private.accounts
    where code = p_actor and role = 'teacher';
$$;

revoke all on function public.booking_teacher_update_topic(text) from public, anon, authenticated;
grant execute on function public.booking_teacher_update_topic(text) to service_role;

create function booking_private.broadcast_teacher_assignment()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
    -- The random topics carry only update signals. Case data stays behind the booking API.
    perform realtime.send(
        '{}'::jsonb, 'assignments_changed', 'teacher-assignments:' || a.teacher_update_topic::text, false
    )
    from booking_private.accounts as a
    where a.role = 'teacher'
      and a.teacher_identity in (lower(old.assigned_teacher_code), lower(new.assigned_teacher_code));
    return null;
exception when others then
    -- A notification outage must not roll back a CTV assignment.
    raise log 'Teacher assignment broadcast unavailable (%).', sqlstate;
    return null;
end;
$$;

create trigger booking_teacher_assignment_changed
after update on booking_private.bookings
for each row when (old.assigned_teacher_code is distinct from new.assigned_teacher_code)
execute function booking_private.broadcast_teacher_assignment();

notify pgrst, 'reload schema';
commit;
