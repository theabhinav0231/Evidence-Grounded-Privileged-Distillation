-- 002: track fulfilment status on orders.
-- Apply with: sqlite3 /var/lib/app/orders.db < /srv/app/migrations/002_add_status.sql
ALTER TABLE orders ADD COLUMN status TEXT NOT NULL DEFAULT 'new';
