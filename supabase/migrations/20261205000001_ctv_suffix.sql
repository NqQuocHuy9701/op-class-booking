begin;

create function public.booking_login_ctv(p_existing text, p_account text)
returns text language plpgsql security definer set search_path = '' as $$
begin
    if exists (select 1 from booking_private.accounts where code = p_existing and role = 'operations') then
        return p_existing;
    end if;
    insert into booking_private.accounts (code, role) values (p_account, 'operations')
    on conflict (code) do nothing;
    return (select code from booking_private.accounts where code = p_account and role = 'operations');
end;
$$;

revoke all on function public.booking_login_ctv(text, text) from public, anon, authenticated;
grant execute on function public.booking_login_ctv(text, text) to service_role;

notify pgrst, 'reload schema';
commit;
