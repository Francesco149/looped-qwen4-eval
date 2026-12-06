// How my scripts use the engine. Run: bun scripts/smoke.js
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createDatabase, loadDatabase } from "../src/engine.js";

const db = createDatabase();
assert.deepEqual(db.exec(readFileSync(new URL("../samples/shop.sql", import.meta.url), "utf8")), []);

const [result] = db.exec("SELECT name, price FROM products WHERE category = 'kitchen' ORDER BY price DESC");
assert.deepEqual(result.columns, ["name", "price"]);
assert.deepEqual(result.rows, [["kettle", 34.9], ["mug", 12]]);

const results = db.exec(`
  INSERT INTO customers (id, name, city) VALUES (5, 'Eli', 'York');
  SELECT city, COUNT(*) AS n FROM customers GROUP BY city ORDER BY city;
  SELECT c.name, p.name AS product FROM orders o
    JOIN customers c ON c.id = o.customer_id
    JOIN products p ON p.id = o.product_id
    WHERE o.quantity > 1 ORDER BY o.id;
`);
assert.equal(results.length, 2);
assert.deepEqual(results[0].rows, [["Hull", 1], ["Leeds", 2], ["York", 2]]);
assert.deepEqual(results[1].rows, [["Ada", "tea"], ["Cleo", "biscuits"], ["Ben", "biscuits"]]);

assert.throws(() => db.exec("SELECT * FROM suppliers"));

const copy = loadDatabase(db.save());
assert.deepEqual(copy.exec("SELECT COUNT(*) AS n FROM orders")[0].rows, [[7]]);

console.log("ok");
