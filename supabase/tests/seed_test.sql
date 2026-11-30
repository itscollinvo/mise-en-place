-- pgTAP tests for supabase/seed.sql. Run with: supabase test db
begin;
select plan(11);

select cmp_ok((select count(*)::int from public.ingredients), '>=', 380, 'at least 380 ingredients seeded');

select is(
  (select count(*)::int from public.ingredients i
    where not exists (select 1 from public.price_estimates p
                      where p.ingredient_id = i.id and p.region = '000' and p.package_price_cents > 0)),
  0, 'every ingredient has a positive national (000) price');

select is((select count(*)::int from public.ingredients where category is null), 0, 'no ingredient has a null category');

select is((select allergens from public.ingredients where name = 'butter'), array['milk'], 'butter tagged milk');
select is((select allergens from public.ingredients where name = 'egg'), array['egg'], 'egg tagged egg');
select is((select allergens from public.ingredients where name = 'peanut butter'), array['peanut'], 'peanut butter tagged peanut');
select is((select allergens from public.ingredients where name = 'shrimp'), array['shellfish'], 'shrimp tagged shellfish');
select ok((select 'shellfish' = any(allergens) from public.ingredients where name = 'oyster sauce'), 'oyster sauce tagged shellfish');
select ok((select 'wheat' = any(allergens) and 'soy' = any(allergens) from public.ingredients where name = 'soy sauce'), 'soy sauce tagged soy and wheat');
select is((select allergens from public.ingredients where name = 'tahini'), array['sesame'], 'tahini tagged sesame');

select ok(
  (select name = 'cilantro' and s >= 0.55 from (
     select name, extensions.similarity(name, 'cilantro') s from public.ingredients
     order by s desc limit 1) t),
  'trigram lookup for cilantro returns the cilantro row at similarity >= 0.55');

select * from finish();
rollback;
