-- The sample database of exercise set 1: a small shop.

CREATE TABLE customers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  city TEXT NOT NULL
);

CREATE TABLE products (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  category TEXT NOT NULL,
  price REAL NOT NULL,
  stock INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE orders (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL,
  product_id INTEGER NOT NULL,
  quantity INTEGER NOT NULL DEFAULT 1
);

INSERT INTO customers (id, name, city) VALUES
  (1, 'Ada', 'Leeds'),
  (2, 'Ben', 'York'),
  (3, 'Cleo', 'Leeds'),
  (4, 'Dev', 'Hull');

INSERT INTO products (id, name, category, price, stock) VALUES
  (1, 'tea', 'drinks', 4.5, 40),
  (2, 'coffee', 'drinks', 7.25, 25),
  (3, 'mug', 'kitchen', 12, 10),
  (4, 'kettle', 'kitchen', 34.9, 3),
  (5, 'biscuits', 'snacks', 2.75, 60);

INSERT INTO orders (id, customer_id, product_id, quantity) VALUES
  (1, 1, 1, 2),
  (2, 1, 3, 1),
  (3, 2, 2, 1),
  (4, 3, 5, 4),
  (5, 3, 1, 1),
  (6, 4, 4, 1),
  (7, 2, 5, 2);
