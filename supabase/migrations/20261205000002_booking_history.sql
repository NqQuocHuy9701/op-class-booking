begin;

create or replace function booking_private.payload(
    b booking_private.bookings, s booking_private.slots
) returns jsonb language sql stable set search_path = '' as $$
    select jsonb_strip_nulls(jsonb_build_object(
        'id', b.id, 'date', s.service_date, 'start', s.start_minute, 'end', s.end_minute,
        'duration', s.end_minute - s.start_minute, 'student', b.student, 'phone', b.phone,
        'note', b.note, 'program', b.program, 'teacher', b.teacher, 'status', b.status,
        'createdAt', b.created_at, 'handledAt', b.handled_at, 'cancelReason', b.cancel_reason
    ));
$$;

create view booking_private.booking_history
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
       case when b.status = 'confirmed' then b.handled_at at time zone 'Asia/Ho_Chi_Minh' end as confirmed_at_vn,
       case when b.status = 'cancelled' then b.handled_at at time zone 'Asia/Ho_Chi_Minh' end as cancelled_at_vn,
       case when b.status = 'false' then b.handled_at at time zone 'Asia/Ho_Chi_Minh' end as marked_false_at_vn,
       b.cancel_reason
from booking_private.bookings b
join booking_private.slots s on s.id = b.slot_id;

revoke all on booking_private.booking_history from public, anon, authenticated;
notify pgrst, 'reload schema';
commit;
