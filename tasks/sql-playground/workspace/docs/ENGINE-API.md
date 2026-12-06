# Engine API

How my scripts call the engine. The app should go through the same calls.

This file only says how things are passed in and out. What a statement *does* is
what SQLite does.

```js
import { createDatabase, loadDatabase } from "../src/engine.js";

const db = createDatabase();      // a new, empty, in-memory database
```

Databases are independent of each other. A script may have many at once.

## Running SQL

```js
const results = db.exec(sql);
```

`sql` is a string with one statement or several, separated by `;` (a `;` after the
last one is allowed). They run in order.

`results` is an array with one entry for each statement **that returns rows**, in
order. Statements that return no rows (`CREATE TABLE`, `INSERT`, `BEGIN`, ...) add
nothing to it. A query that finds no rows still has its entry, with `rows: []`.

```js
{
  columns: ["name", "price"],             // the column names, in order
  rows: [["tea", 4.5], ["mug", 12]]       // one array per row, values in column order
}
```

A value is

| the value is       | in JS       |
|--------------------|-------------|
| an integer, a real | a number    |
| text               | a string    |
| NULL               | `null`      |

and nothing else.

## Errors

A statement that fails makes `exec` throw an `Error`. The message is yours to word.
The database stays usable afterwards.

## Save and load

```js
const saved = db.save();              // a string, in whatever format you like
const again = loadDatabase(saved);    // a new database with everything back
```
