-- T12/2026-LLV, rows 95-104. Column E contains registered teachers.
insert into booking_private.slots (service_date, start_minute, end_minute, registered)
select date '2026-12-06', starts, ends, registered
from (values
    (900,  920,  9), -- 15:00-15:20
    (925,  945,  9), -- 15:25-15:45
    (950,  970,  9), -- 15:50-16:10
    (975,  995,  9), -- 16:15-16:35
    (1000, 1020, 6), -- 16:40-17:00
    (1025, 1045, 4), -- 17:05-17:25
    (1140, 1160, 13), -- 19:00-19:20
    (1165, 1185, 14), -- 19:25-19:45
    (1190, 1210, 15), -- 19:50-20:10
    (1215, 1235, 15) -- 20:15-20:35
) as verified_slots(starts, ends, registered)
on conflict (service_date, start_minute, end_minute) do nothing;
