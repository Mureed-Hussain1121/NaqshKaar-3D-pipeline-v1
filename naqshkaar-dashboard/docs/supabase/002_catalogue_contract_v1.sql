-- Naqshkaar catalogue contract, version 1 (contract/catalogue-product/v1/schema.json).
-- FOR THE OWNER TO REVIEW AND RUN in Supabase -> SQL Editor. Nothing in this repository runs it.
--
-- ADDITIVE ONLY: new, empty columns and one index. No row is changed, nothing is renamed or removed, and every query the
-- app makes today keeps working. Safe to run again. It includes everything 001_publish_support.sql adds.
-- Afterwards `naqshkaar-dashboard supabase-check` shows the new columns as present.

begin;

alter table public.products
  add column if not exists source_product_id    text,     -- the store's own id of this exact colour and size
  add column if not exists line_id              text,     -- groups the colours and sizes of one product
  add column if not exists variant_label        text,     -- 'Red', '3 Seater'; empty when there are no variants
  add column if not exists in_stock             boolean,  -- false: not offered in new designs; empty: not known
  add column if not exists dimension_source     text,     -- scraped_spec | parsed_text | manual
  add column if not exists dimension_confidence text,     -- high | medium
  add column if not exists components           jsonb,    -- the parts of a set, sizes in cm as text
  add column if not exists retailer             text,
  add column if not exists product_url          text,
  add column if not exists price_checked_at     timestamptz;

create index if not exists products_line_id_idx on public.products (line_id);

-- One row per product page (the publisher also checks before writing). If this line fails, two rows share a
-- product_url: the whole script is undone, nothing has changed; fix the duplicate and run it again.
create unique index if not exists products_product_url_key on public.products (product_url);

commit;

-- To undo (only before anything is published with the new columns):
--   alter table public.products drop column line_id, drop column variant_label, drop column in_stock;
