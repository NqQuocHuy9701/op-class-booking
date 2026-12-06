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
    select entry into slot from jsonb_array_elements(public.booking_operations_slots(ctv)) as entry
    where entry->>'date' = day::text and entry->>'start' = '1140';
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
    select entry into slot from jsonb_array_elements(public.booking_operations_slots(ctv)) as entry
    where entry->>'date' = day::text and entry->>'start' = '1140';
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
            select entry into slot from jsonb_array_elements(public.booking_operations_slots(ctv)) as entry
            where entry->>'date' = day::text and entry->>'start' = '1140';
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

do $$
declare
    sale text := repeat('e', 64);
    other_sale text := repeat('f', 64);
    ctv text := repeat('1', 64);
    teacher text := repeat('2', 64);
    other_teacher text := repeat('3', 64);
    day date := (now() at time zone 'Asia/Ho_Chi_Minh')::date + 2;
    saved jsonb;
    visible jsonb;
begin
    perform public.booking_login(sale, 'sale');
    perform public.booking_login(other_sale, 'sale');
    perform public.booking_login_ctv(sale, ctv);
    perform public.booking_import_slots(jsonb_build_array(
        jsonb_build_object('date', day, 'start', 1140, 'end', 1160, 'registered', 3)
    ));
    insert into booking_private.slot_teachers (slot_id, teacher_code, teacher_name)
    select id, roster.code, roster.name from booking_private.slots
    cross join (values ('LinhNDK', 'Linh'), ('MaiTH', 'Mai')) as roster(code, name)
    where service_date = day;
    if not public.booking_login_teacher(teacher, 'linhndk')
       or not public.booking_login_teacher(other_teacher, 'maith')
       or public.booking_login_teacher(repeat('4', 64), 'unknown') then
        raise exception 'Teacher login must match a registered code';
    end if;
    if has_function_privilege('anon', 'public.booking_login_teacher(text,text)', 'execute')
       or has_function_privilege('authenticated', 'public.booking_submit_teacher_result(text,text,text,text)', 'execute') then
        raise exception 'Teacher RPCs must be server-only';
    end if;
    perform public.booking_create(sale, jsonb_build_object(
        'id', 'demo-qa', 'date', day, 'start', 1140, 'end', 1160, 'student', 'Student',
        'phone', '0912345678', 'note', 'QA', 'program', 'English', 'teacher', 'VN'
    ));
    perform public.booking_assign_teacher(ctv, 'demo-qa', 'LinhNDK');
    visible := public.booking_list(teacher);
    if jsonb_array_length(visible) <> 1 or visible->0->>'id' is distinct from 'demo-qa'
       or visible->0 ? 'phone' or public.booking_list(other_teacher) <> '[]'::jsonb then
        raise exception 'Teacher booking visibility is incorrect';
    end if;
    if public.booking_submit_teacher_result(other_teacher, 'demo-qa', 'Not assigned', null) is not null then
        raise exception 'Unassigned teacher wrote a result';
    end if;
    saved := public.booking_submit_teacher_result(teacher, 'demo-qa', 'First result', null);
    if saved->>'status' is distinct from 'result_ready'
       or saved->'teacherResult'->>'teacherName' is distinct from 'Linh'
       or public.booking_submit_teacher_result(teacher, 'demo-qa', 'First result', null) is distinct from saved then
        raise exception 'Teacher result failed to publish or retry idempotently';
    end if;
    begin
        perform public.booking_submit_teacher_result(teacher, 'demo-qa', 'Stale edit', null);
        raise exception 'Stale edit overwrote the result';
    exception when sqlstate 'P4005' then
        null;
    end;
    saved := public.booking_submit_teacher_result(
        teacher, 'demo-qa', 'Updated result', saved->'teacherResult'->>'submittedAt'
    );
    if public.booking_list(sale)->0->'teacherResult' is distinct from saved->'teacherResult'
       or (select result->'teacherResult' from jsonb_array_elements(public.booking_list(ctv)) as result
           where result->>'id' = 'demo-qa') is distinct from saved->'teacherResult'
       or public.booking_list(other_sale) <> '[]'::jsonb
       or jsonb_array_length(public.booking_list(sale)->0->'statusHistory') is distinct from 1 then
        raise exception 'Result and status history are not scoped to the staff who should receive them';
    end if;
    perform public.booking_assign_teacher(ctv, 'demo-qa', 'MaiTH');
    if public.booking_list(teacher) <> '[]'::jsonb
       or public.booking_submit_teacher_result(teacher, 'demo-qa', 'Lost assignment', null) is not null then
        raise exception 'Reassignment must remove access immediately';
    end if;
    perform public.booking_update_status(ctv, 'demo-qa', 'cancelled', 'Rescheduled');
    if public.booking_list(other_teacher) <> '[]'::jsonb
       or public.booking_submit_teacher_result(other_teacher, 'demo-qa', 'Cancelled', null) is not null then
        raise exception 'Cancelled bookings must be unavailable to the teacher';
    end if;
end;
$$;

do $$
declare
    sale text := repeat('9', 64);
    other_sale text := repeat('0', 64);
    ctv text := repeat('a1', 32);
    day date := (now() at time zone 'Asia/Ho_Chi_Minh')::date + 4;
    saved jsonb;
    reviewed jsonb;
    audit_event jsonb;
begin
    perform public.booking_login(sale, 'sale');
    perform public.booking_login(other_sale, 'sale');
    perform public.booking_login_ctv(sale, ctv);
    perform public.booking_import_slots(jsonb_build_array(
        jsonb_build_object('date', day, 'start', 1140, 'end', 1160, 'registered', 2)
    ));
    insert into booking_private.slot_teachers (slot_id, teacher_code, teacher_name)
    select id, 'CancelGV', 'Demo teacher'
    from booking_private.slots where service_date = day and start_minute = 1140;
    perform public.booking_create(sale, jsonb_build_object(
        'id', 'sale-cancel-qa', 'date', day, 'start', 1140, 'end', 1160, 'student', 'Student',
        'phone', '0912345678', 'note', 'QA', 'program', 'English', 'teacher', 'VN'
    ));
    perform public.booking_update_status(ctv, 'sale-cancel-qa', 'confirmed', null);
    perform public.booking_assign_teacher(ctv, 'sale-cancel-qa', 'CancelGV');
    if public.booking_cancel_sale(other_sale, 'sale-cancel-qa', 'Wrong account') is not null
       or has_function_privilege('anon', 'public.booking_cancel_sale(text,text,text)', 'execute') then
        raise exception 'Only the owner can use the Sale cancellation path';
    end if;
    begin
        perform public.booking_cancel_sale(sale, 'sale-cancel-qa', E' \t ');
        raise exception 'A cancellation reason must be required';
    exception when invalid_parameter_value then
        null;
    end;
    saved := public.booking_cancel_sale(sale, 'sale-cancel-qa', 'Parent changed schedule');
    if saved->>'status' is distinct from 'cancelled'
       or public.booking_cancel_sale(sale, 'sale-cancel-qa', 'Retry') is distinct from saved
       or saved->'statusHistory'->1 ? 'actorRole' then
        raise exception 'Sale cancellation failed, duplicated, or disclosed the CTV audit fields';
    end if;
    select entry into reviewed from jsonb_array_elements(public.booking_list(ctv)) as entry
    where entry->>'id' = 'sale-cancel-qa';
    audit_event := reviewed->'statusHistory'->1;
    if (audit_event->>'actorRole', audit_event->>'previousStatus', audit_event->>'cancelReason', audit_event->>'handledAt')
       is distinct from ('sale'::text, 'confirmed'::text, 'Parent changed schedule'::text, saved->>'handledAt')
       or jsonb_array_length(reviewed->'statusHistory') is distinct from 2
       or reviewed ? 'assignedTeacher'
       or not exists (select from booking_private.booking_status_events
                      where booking_id = 'sale-cancel-qa' and status = 'cancelled' and handled_by = sale)
       or public.booking_assignment_options(ctv, 'sale-cancel-qa')->'history'->0->>'action' is distinct from 'cancelled' then
        raise exception 'CTV audit or teacher assignment release is incomplete';
    end if;
end;
$$;

rollback;
