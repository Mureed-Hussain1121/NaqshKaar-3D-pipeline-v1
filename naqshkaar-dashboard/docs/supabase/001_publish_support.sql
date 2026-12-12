-- Naqshkaar dashboard: publishing support for the live Supabase `products` table.
-- Run once in Supabase -> SQL Editor. Safe to run again. ADDITIVE ONLY: nothing is renamed, changed
-- or removed, so every query Naqshkaar already makes keeps working exactly as before.
--
-- Checked on 2026-12-13: the 7 existing rows all have a different product_url, so the unique index
-- below can be created. If it fails with "could not create unique index", two rows share a
-- product_url: keep one and run again.

-- 1. One row per store product page. The publisher already looks rows up by product_url before
--    writing; this makes a duplicate impossible even if two people publish at the same moment.
create unique index if not exists products_product_url_key on public.products (product_url);

-- 2. Optional extra facts the publisher can send (Naqshkaar ignores columns it does not read).
--    After running this, set SUPABASE_EXTRA_COLUMNS=true in naqshkaar-dashboard/backend/.env.
alter table public.products
  add column if not exists source_product_id   text,  -- the store's own id (Habitt: the page handle)
  add column if not exists dimension_source    text,  -- scraped_spec | parsed_text | manual
  add column if not exists dimension_confidence text; -- high | medium | low
