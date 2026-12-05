begin;

do $$
declare
    sale text := repeat('a', 64);
    ctv text := repeat('b', 64);
    day date := (now() at time zone 'Asia/Ho_Chi_Minh')::date + 1;
    sample jsonb;
    appointment jsonb;
    next_status text;
begin
    perform public.booking_login(sale, 'sale');
    perform public.booking_login_ctv(sale, ctv);
    perform public.booking_import_slots(jsonb_build_array(
        jsonb_build_object('date', day, 'start', 1140, 'end', 1160, 'registered', 14)
    ));
    sample := jsonb_build_object(
        'date', day, 'start', 1140, 'end', 1160, 'student', 'Test',
        'phone', '0912345678', 'note', 'QA', 'program', 'English', 'teacher', 'VN'
    );
    begin
        perform public.booking_create(sale, sample || jsonb_build_object('id', 'empty', 'note', E' \t '));
        raise exception 'Empty notes must fail';
    exception when invalid_parameter_value then
        null;
    end;
    for i in 1..13 loop
        appointment := public.booking_create(sale, sample || jsonb_build_object('id', 'qa-' || i));
        if appointment is null or appointment->>'createdAt' is null then
            raise exception 'Expected a timestamped booking at attempt %', i;
        end if;
    end loop;
    if public.booking_create(sale, sample || jsonb_build_object('id', 'qa-14')) is not null then
        raise exception '14 teachers should allow only 13 bookings';
    end if;
    begin
        perform public.booking_update_status(sale, 'qa-1', 'confirmed', null);
        raise exception 'Sale must not update CTV status';
    exception when insufficient_privilege then
        null;
    end;
    begin
        perform public.booking_update_status(ctv, 'qa-1', 'cancelled', '');
        raise exception 'Cancellation requires a reason';
    exception when invalid_parameter_value then
        null;
    end;
    foreach next_status in array array['confirmed', 'false', 'cancelled', 'result_ready'] loop
        appointment := public.booking_update_status(ctv, 'qa-1', next_status, 'Review reason');
        if appointment->>'status' is distinct from next_status then
            raise exception 'Transition to % failed', next_status;
        end if;
    end loop;
    if jsonb_array_length(appointment->'statusHistory') is distinct from 4
       or appointment->'statusHistory'->2->>'cancelReason' is distinct from 'Review reason' then
        raise exception 'Status history must retain each update and the cancellation reason';
    end if;
    if not exists (select 1 from booking_private.booking_history where booking_id = 'qa-1'
                   and cancelled_at_vn is not null and marked_false_at_vn is not null and result_ready_at_vn is not null) then
        raise exception 'Status timestamps are missing';
    end if;
end;
$$;

rollback;
