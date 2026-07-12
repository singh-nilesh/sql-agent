"""
db_setup.py
Creates and seeds the demo SQLite database from schema.json sample data.
Run once: python db_setup.py
"""

import json
import os
import sqlite3
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()

DB_PATH     = Path(os.getenv("src")) / "articacts"/ "ecommerce.db"
SCHEMA_PATH = Path(os.getenv("src")) / "articacts" / "schema.json"

os.makedirs(DB_PATH.parent, exist_ok=True)


DDL = """
CREATE TABLE IF NOT EXISTS categories (
    category_id   INTEGER PRIMARY KEY,
    category_name VARCHAR(50),
    parent_id     INTEGER,
    description   TEXT,
    FOREIGN KEY (parent_id) REFERENCES categories(category_id)
);

CREATE TABLE IF NOT EXISTS customers (
    customer_id INTEGER PRIMARY KEY,
    first_name  VARCHAR(50),
    last_name   VARCHAR(50),
    email       VARCHAR(100) UNIQUE,
    city        VARCHAR(50),
    country     VARCHAR(50),
    created_at  DATE,
    is_premium  BOOLEAN
);

CREATE TABLE IF NOT EXISTS products (
    product_id   INTEGER PRIMARY KEY,
    product_name VARCHAR(100),
    category_id  INTEGER,
    price        DECIMAL(10,2),
    stock_qty    INTEGER,
    brand        VARCHAR(50),
    rating       DECIMAL(3,2),
    is_active    BOOLEAN,
    FOREIGN KEY (category_id) REFERENCES categories(category_id)
);

CREATE TABLE IF NOT EXISTS orders (
    order_id      INTEGER PRIMARY KEY,
    customer_id   INTEGER,
    order_date    DATE,
    status        VARCHAR(20),
    total_amount  DECIMAL(10,2),
    shipping_city VARCHAR(50),
    discount      DECIMAL(5,2),
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
);

CREATE TABLE IF NOT EXISTS order_items (
    item_id    INTEGER PRIMARY KEY,
    order_id   INTEGER,
    product_id INTEGER,
    quantity   INTEGER,
    unit_price DECIMAL(10,2),
    FOREIGN KEY (order_id)   REFERENCES orders(order_id),
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);

CREATE TABLE IF NOT EXISTS reviews (
    review_id     INTEGER PRIMARY KEY,
    product_id    INTEGER,
    customer_id   INTEGER,
    rating        INTEGER,
    review_text   TEXT,
    review_date   DATE,
    helpful_votes INTEGER,
    FOREIGN KEY (product_id)  REFERENCES products(product_id),
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
);
"""

SEED = """
INSERT OR IGNORE INTO categories VALUES
  (1, 'Electronics',    NULL, 'All electronic devices'),
  (2, 'Clothing',       NULL, 'Apparel and accessories'),
  (3, 'Headphones',     1,    'Audio headphones and earbuds'),
  (4, 'Smartphones',    1,    'Mobile phones'),
  (5, 'T-Shirts',       2,    'Casual tops');

INSERT OR IGNORE INTO customers VALUES
  (1001, 'Alice',   'Johnson', 'alice@example.com',   'Mumbai',   'India',  '2022-03-15', 1),
  (1002, 'Bob',     'Smith',   'bob@example.com',     'Delhi',    'India',  '2021-07-20', 0),
  (1003, 'Carol',   'Lee',     'carol@example.com',   'London',   'UK',     '2023-01-10', 1),
  (1004, 'David',   'Brown',   'david@example.com',   'New York', 'USA',    '2020-11-05', 0),
  (1005, 'Eva',     'Garcia',  'eva@example.com',     'Madrid',   'Spain',  '2022-06-18', 1);

INSERT OR IGNORE INTO products VALUES
  (501, 'Wireless Headphones',  3, 49.99,  200, 'SoundMax',  4.35, 1),
  (502, 'Noise Cancelling Buds',3, 89.99,  150, 'AudioPro',  4.60, 1),
  (503, 'Budget Headphones',    3, 19.99,  500, 'CheapSound',3.80, 1),
  (504, 'Smartphone X12',       4, 699.00,  80, 'TechCorp',  4.50, 1),
  (505, 'Classic White Tee',    5, 15.99, 1000, 'StyleCo',   4.10, 1),
  (506, 'Premium Black Tee',    5, 29.99,  400, 'StyleCo',   4.40, 1);

INSERT OR IGNORE INTO orders VALUES
  (9001, 1001, '2024-01-20', 'delivered', 149.97, 'Mumbai',  10.00),
  (9002, 1002, '2024-02-14', 'shipped',    89.99,  'Delhi',   0.00),
  (9003, 1003, '2024-03-01', 'delivered',  19.99,  'London',  0.00),
  (9004, 1001, '2024-03-15', 'pending',   699.00,  'Mumbai',   5.00),
  (9005, 1004, '2024-04-01', 'delivered',  45.98,  'New York', 0.00),
  (9006, 1005, '2024-04-10', 'cancelled',  49.99,  'Madrid',   0.00);

INSERT OR IGNORE INTO order_items VALUES
  (1, 9001, 501, 2, 49.99),
  (2, 9001, 505, 1, 15.99),
  (3, 9002, 502, 1, 89.99),
  (4, 9003, 503, 1, 19.99),
  (5, 9004, 504, 1, 699.00),
  (6, 9005, 505, 2, 15.99),
  (7, 9005, 506, 1, 29.99),
  (8, 9006, 501, 1, 49.99);

INSERT OR IGNORE INTO reviews VALUES
  (201, 501, 1001, 4, 'Great sound quality!',       '2024-01-25', 12),
  (202, 502, 1003, 5, 'Best noise cancelling ever', '2024-03-05',  8),
  (203, 503, 1002, 3, 'Decent for the price',       '2024-02-18',  3),
  (204, 504, 1001, 5, 'Incredible smartphone',      '2024-03-20',  5),
  (205, 505, 1004, 4, 'Comfortable and soft',       '2024-04-03',  2),
  (206, 501, 1005, 4, 'Good value headphones',      '2024-04-12',  1);
"""


def setup():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(DDL)
    conn.executescript(SEED)
    conn.commit()
    conn.close()
    print(f"[DB] Database ready at {DB_PATH}")


if __name__ == "__main__":
    setup()