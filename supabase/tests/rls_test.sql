-- pgTAP RLS tests. Run with: supabase test db
begin;
select plan(19);

-- Fixtures (inserted as the superuser/postgres role, which bypasses RLS).
insert into auth.users (id, instance_id, aud, role, email) values
  ('aaaaaaaa-0000-0000-0000-000000000001', '00000000-0000-0000-0000-000000000000', 'authenticated', 'authenticated', 'a@example.com'),
  ('bbbbbbbb-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000000', 'authenticated', 'authenticated', 'b@example.com');
insert into public.profiles (id, display_name) values
  ('aaaaaaaa-0000-0000-0000-000000000001', 'Alice'),
  ('bbbbbbbb-0000-0000-0000-000000000002', 'Bob');
insert into public.recipes (id, user_id, title) values
  ('aaaaaaaa-1111-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', 'Alice soup'),
  ('bbbbbbbb-1111-0000-0000-000000000002', 'bbbbbbbb-0000-0000-0000-000000000002', 'Bob stew');
insert into public.recipe_steps (recipe_id, position, text) values
  ('bbbbbbbb-1111-0000-0000-000000000002', 1, 'Simmer');
insert into public.meal_plans (id, user_id, week_start) values
  ('aaaaaaaa-2222-0000-0000-000000000001', 'aaaaaaaa-0000-0000-0000-000000000001', '2026-01-05'),
  ('bbbbbbbb-2222-0000-0000-000000000002', 'bbbbbbbb-0000-0000-0000-000000000002', '2026-01-05');
insert into public.ingredients (id, name) values
  ('cccccccc-0000-0000-0000-000000000001', 'test onion');
insert into public.jobs (kind) values ('extract_recipe');

-- Act as user A.
set local role authenticated;
set local request.jwt.claims = '{"sub":"aaaaaaaa-0000-0000-0000-000000000001","role":"authenticated"}';

-- Own rows are readable.
select is((select count(*)::int from public.profiles), 1, 'A sees exactly one profile');
select is((select display_name from public.profiles), 'Alice', 'A sees own profile');
select is((select count(*)::int from public.recipes), 1, 'A sees only own recipes');
select is((select count(*)::int from public.meal_plans), 1, 'A sees only own meal plans');

-- Other user's rows are invisible.
select is((select count(*)::int from public.profiles where id = 'bbbbbbbb-0000-0000-0000-000000000002'), 0, 'A cannot read B profile');
select is((select count(*)::int from public.recipes where user_id = 'bbbbbbbb-0000-0000-0000-000000000002'), 0, 'A cannot read B recipes');
select is((select count(*)::int from public.meal_plans where user_id = 'bbbbbbbb-0000-0000-0000-000000000002'), 0, 'A cannot read B meal plans');
select is((select count(*)::int from public.recipe_steps), 0, 'A cannot read B recipe steps (child table)');

-- Updates against B's rows affect nothing (checked from B's side below).
update public.profiles set display_name = 'hacked' where id = 'bbbbbbbb-0000-0000-0000-000000000002';
update public.recipes set title = 'hacked' where id = 'bbbbbbbb-1111-0000-0000-000000000002';
update public.meal_plans set explanation = 'hacked' where id = 'bbbbbbbb-2222-0000-0000-000000000002';

-- Own writes work.
update public.profiles set display_name = 'Alice2' where id = 'aaaaaaaa-0000-0000-0000-000000000001';
select is((select display_name from public.profiles), 'Alice2', 'A can update own profile');
select lives_ok($$insert into public.recipes (user_id, title) values ('aaaaaaaa-0000-0000-0000-000000000001', 'Alice pie')$$, 'A can insert own recipe');
select lives_ok($$insert into public.recipe_steps (recipe_id, position, text) values ('aaaaaaaa-1111-0000-0000-000000000001', 1, 'Stir')$$, 'A can insert step on own recipe');

-- Cannot write as or into B.
select throws_ok($$insert into public.recipes (user_id, title) values ('bbbbbbbb-0000-0000-0000-000000000002', 'spoof')$$, '42501', null, 'A cannot insert a recipe owned by B');
select throws_ok($$insert into public.recipe_steps (recipe_id, position, text) values ('bbbbbbbb-1111-0000-0000-000000000002', 2, 'spoof')$$, '42501', null, 'A cannot insert a step on B recipe');

-- Reference data: readable, not writable. jobs: not accessible.
select is((select count(*)::int from public.ingredients where name = 'test onion'), 1, 'authenticated can read ingredients');
select throws_ok($$insert into public.ingredients (name) values ('nope')$$, '42501', null, 'authenticated cannot write ingredients');
select throws_ok($$select * from public.jobs$$, '42501', null, 'authenticated cannot touch jobs');

-- B's data is untouched, from B's perspective.
set local request.jwt.claims = '{"sub":"bbbbbbbb-0000-0000-0000-000000000002","role":"authenticated"}';
select is((select display_name from public.profiles), 'Bob', 'B profile unchanged by A');
select is((select title from public.recipes), 'Bob stew', 'B recipe unchanged by A');

-- Anon: no access to user tables.
set local role anon;
set local request.jwt.claims = '{"role":"anon"}';
select throws_ok($$select * from public.profiles$$, '42501', null, 'anon cannot read profiles');

select * from finish();
rollback;
