begin;

do $$
declare
    sale text := repeat('a', 64);
    another_sale text := repeat('d', 64);
    ctv text := repeat('b', 64);
    day date := (now() at time zone 'Asia/Ho_Chi_Minh')::date + 1;
    sample jsonb;
    appointment jsonb;
    slot jsonb;
    next_status text;
begin
    perform public.booking_login(sale, 'sale');
    perform public.booking_login(another_sale, 'sale');
    perform public.booking_login_ctv(sale, ctv);
    perform public.booking_import_slots(jsonb_build_array(
        jsonb_build_object('date', day, 'start', 1140, 'end', 1160, 'registered', 14)
    ));
    begin
        perform public.booking_operations_slots(sale);
        raise exception 'Sale must not see the CTV capacity view';
    exception when insufficient_privilege then
        null;
    end;
    slot := public.booking_operations_slots(ctv)->0;
    if (slot->>'registered', slot->>'capacity', slot->>'booked', slot->>'remaining', slot->>'closed')
       is distinct from ('14'::text, '13'::text, '0'::text, '13'::text, 'false'::text) then
        raise exception 'Expected 13 open places for 14 teachers';
    end if;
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
    slot := public.booking_operations_slots(ctv)->0;
    if (slot->>'booked', slot->>'remaining') is distinct from ('13'::text, '0'::text) then
        raise exception 'CTV should see that the slot is full';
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
        if next_status = 'confirmed' and not exists (
            select 1 from jsonb_array_elements(public.booking_list(sale)) as b
            where b->>'id' = 'qa-1' and jsonb_array_length(b->'statusHistory') = 1
              and b->'statusHistory'->0->>'status' = 'confirmed'
        ) then
            raise exception 'The owner must see the first status update';
        end if;
        if next_status = 'cancelled' then
            slot := public.booking_operations_slots(ctv)->0;
            if (slot->>'booked', slot->>'remaining') is distinct from ('12'::text, '1'::text) then
                raise exception 'Cancellation must return a place in the CTV view';
            end if;
        end if;
    end loop;
    if jsonb_array_length(appointment->'statusHistory') is distinct from 4
       or appointment->'statusHistory'->2->>'cancelReason' is distinct from 'Review reason' then
        raise exception 'Status history must retain each update and the cancellation reason';
    end if;
    if not exists (
        select 1 from jsonb_array_elements(public.booking_list(sale)) as b
        where b->>'id' = 'qa-1' and b->'statusHistory' = appointment->'statusHistory'
    ) or public.booking_list(another_sale) <> '[]'::jsonb then
        raise exception 'Sale must see only the history of bookings they own';
    end if;
    if not exists (select 1 from booking_private.booking_history where booking_id = 'qa-1'
                   and cancelled_at_vn is not null and marked_false_at_vn is not null and result_ready_at_vn is not null) then
        raise exception 'Status timestamps are missing';
    end if;
end;
$$;

rollback;
