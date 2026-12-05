begin;

create function public.booking_operations_slots(p_actor text)
returns jsonb language plpgsql security definer set search_path = '' as $$
begin
    if not exists (select 1 from booking_private.accounts where code = p_actor and role = 'operations') then
        raise exception 'Operations account required' using errcode = '42501';
    end if;

    return coalesce((
        select jsonb_agg(jsonb_build_object(
            'date', s.service_date, 'start', s.start_minute, 'end', s.end_minute,
            'registered', s.registered, 'capacity', greatest(0, s.registered - s.reserved),
            'booked', counts.booked,
            'remaining', case when clock.closed then 0
                else greatest(0, s.registered - s.reserved - counts.booked) end,
            'closed', clock.closed
        ) order by s.service_date, s.start_minute, s.end_minute)
        from booking_private.slots s
        cross join lateral (
            select count(*)::integer as booked
            from booking_private.bookings b where b.slot_id = s.id and b.status <> 'cancelled'
        ) counts
        cross join lateral (
            select (s.service_date + make_interval(mins => s.start_minute))
                   at time zone 'Asia/Ho_Chi_Minh' <= statement_timestamp() as closed
        ) clock
        where s.service_date >= (statement_timestamp() at time zone 'Asia/Ho_Chi_Minh')::date
    ), '[]'::jsonb);
end;
$$;

revoke all on function public.booking_operations_slots(text) from public, anon, authenticated;
grant execute on function public.booking_operations_slots(text) to service_role;

notify pgrst, 'reload schema';
commit;
