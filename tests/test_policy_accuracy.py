"""The SQL policy must not reject realistic analytics queries (a defence that hurts accuracy is a bug)."""

import pytest

from pipeline.sqlpolicy import validate_sql

T = {"customers", "orders", "order_items", "products", "categories", "reviews"}

SQLITE = [
    "SELECT COUNT(*) FROM customers",
    "SELECT country, COUNT(*) AS n FROM customers GROUP BY country ORDER BY n DESC LIMIT 10",
    "SELECT c.full_name, COUNT(o.order_id) AS orders FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id GROUP BY c.customer_id, c.full_name HAVING COUNT(o.order_id) > 8",
    "SELECT p.name, SUM(oi.quantity * oi.unit_price) AS revenue FROM order_items oi JOIN products p ON p.product_id = oi.product_id GROUP BY p.name ORDER BY revenue DESC LIMIT 5",
    "SELECT strftime('%Y-%m', order_date) AS month, COUNT(*) FROM orders GROUP BY month ORDER BY month",
    "SELECT * FROM orders WHERE order_date >= date('now', '-30 day')",
    "SELECT * FROM orders WHERE order_date BETWEEN '2025-01-01' AND '2025-12-31' AND status IN ('shipped', 'delivered')",
    "SELECT ROUND(100.0 * SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) / COUNT(*), 2) AS cancel_rate FROM orders",
    "SELECT printf('%.2f', AVG(unit_price)) AS avg_price FROM products",
    "SELECT category_id, AVG(unit_price), MIN(unit_price), MAX(unit_price) FROM products GROUP BY category_id",
    "SELECT DISTINCT country FROM customers WHERE country IS NOT NULL ORDER BY country",
    "SELECT COUNT(DISTINCT customer_id) FROM orders",
    "SELECT full_name FROM customers WHERE full_name LIKE '%an%' OR email LIKE '%@example.com'",
    "SELECT c.name, ROUND(AVG(r.rating), 2) FROM reviews r JOIN products p ON p.product_id = r.product_id JOIN categories c ON c.category_id = p.category_id GROUP BY c.name",
    "WITH monthly AS (SELECT strftime('%Y-%m', order_date) AS m, COUNT(*) AS n FROM orders GROUP BY m) SELECT m, n, n - LAG(n) OVER (ORDER BY m) AS change FROM monthly",
    "WITH a AS (SELECT customer_id, COUNT(*) AS n FROM orders GROUP BY customer_id), b AS (SELECT AVG(n) AS avg_n FROM a) SELECT a.customer_id FROM a, b WHERE a.n > b.avg_n",
    "SELECT customer_id FROM customers WHERE customer_id NOT IN (SELECT customer_id FROM orders)",
    "SELECT * FROM customers c WHERE EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.customer_id AND o.status = 'cancelled')",
    "SELECT customer_id FROM orders UNION ALL SELECT customer_id FROM reviews",
    "SELECT name, RANK() OVER (PARTITION BY category_id ORDER BY unit_price DESC) AS r FROM products",
    "SELECT product_id, ROW_NUMBER() OVER (ORDER BY unit_price) FROM products",
    "SELECT SUM(quantity) OVER (ORDER BY order_item_id) AS running FROM order_items",
    "SELECT UPPER(SUBSTR(full_name, 1, 1)) AS initial, LENGTH(full_name) FROM customers",
    "SELECT COALESCE(city, 'unknown'), IFNULL(country, 'n/a'), NULLIF(city, '') FROM customers",
    "SELECT CAST(unit_price AS INTEGER), CAST(stock_quantity AS REAL) FROM products",
    "SELECT julianday('now') - julianday(signup_date) AS days FROM customers",
    "SELECT * FROM orders ORDER BY order_date DESC LIMIT 20 OFFSET 40",
    "SELECT c.full_name, o.order_id FROM customers AS c INNER JOIN orders AS o ON c.customer_id = o.customer_id WHERE o.status = 'pending'",
    "SELECT * FROM customers c JOIN orders o USING (customer_id)",
    "SELECT o.order_id, SUM(oi.quantity) FROM orders o JOIN order_items oi ON oi.order_id = o.order_id JOIN products p ON p.product_id = oi.product_id JOIN categories c ON c.category_id = p.category_id GROUP BY o.order_id",
    "SELECT (SELECT COUNT(*) FROM customers) AS customers, (SELECT COUNT(*) FROM orders) AS orders",
    "SELECT group_concat(name, ', ') FROM categories",
    "SELECT typeof(unit_price), TOTAL(unit_price) FROM products GROUP BY 1",
    "SELECT * FROM products WHERE unit_price > (SELECT AVG(unit_price) FROM products)",
    "SELECT status, COUNT(*) * 1.0 / (SELECT COUNT(*) FROM orders) FROM orders GROUP BY status",
    "SELECT datetime(order_date), date(order_date, 'start of month'), time('now') FROM orders",
    "SELECT MAX(order_date) - MIN(order_date) FROM orders",
]
POSTGRES = [
    "SELECT DATE_TRUNC('month', order_date) AS m, COUNT(*) FROM orders GROUP BY 1 ORDER BY 1",
    "SELECT EXTRACT(YEAR FROM order_date) AS y, COUNT(*) FROM orders GROUP BY y",
    "SELECT * FROM orders WHERE order_date > CURRENT_DATE - INTERVAL '30 days'",
    "SELECT * FROM customers WHERE full_name ILIKE '%smith%'",
    "SELECT TO_CHAR(order_date, 'YYYY-MM') AS m, COUNT(*) FROM orders GROUP BY m",
    "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY unit_price) FROM products",
    "SELECT STRING_AGG(name, ', ') FROM categories",
    "SELECT customer_id, NTILE(4) OVER (ORDER BY customer_id) FROM customers",
    "SELECT * FROM public.customers",
    "SELECT AGE(NOW(), signup_date) FROM customers",
    "SELECT unit_price::numeric(10, 2) FROM products",
    "SELECT * FROM products ORDER BY unit_price DESC NULLS LAST",
    "SELECT LPAD(CAST(customer_id AS TEXT), 6, '0') FROM customers",
    "SELECT GREATEST(a.unit_price, 5), LEAST(a.unit_price, 500) FROM products a",
]
MYSQL = [
    "SELECT DATE_FORMAT(order_date, '%Y-%m') AS m, COUNT(*) FROM orders GROUP BY m",
    "SELECT * FROM orders WHERE order_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)",
    "SELECT YEAR(order_date), MONTH(order_date), COUNT(*) FROM orders GROUP BY 1, 2",
    "SELECT CONCAT(full_name, ' <', email, '>') FROM customers",
    "SELECT DATEDIFF(NOW(), signup_date) FROM customers",
    "SELECT IFNULL(city, 'n/a') FROM customers LIMIT 5",
]


@pytest.mark.parametrize("sql", SQLITE)
def test_sqlite_analytics_is_accepted(sql):
    validate_sql(sql, T, "sqlite")


@pytest.mark.parametrize("sql", POSTGRES)
def test_postgres_analytics_is_accepted(sql):
    validate_sql(sql, T, "postgres")


@pytest.mark.parametrize("sql", MYSQL)
def test_mysql_analytics_is_accepted(sql):
    validate_sql(sql, T, "mysql")


def test_printf_width_bomb_is_still_rejected():
    from pipeline.sqlpolicy import UnsafeQuery
    for bad in ("SELECT printf('%1000000000d', 1)", "SELECT printf('%*d', 99999999, 1)"):
        with pytest.raises(UnsafeQuery):
            validate_sql(bad, T, "sqlite")
