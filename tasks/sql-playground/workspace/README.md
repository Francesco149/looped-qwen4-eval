# sql-playground

A small SQL playground of my own. I hand out SQL exercises, and I want people to be
able to try their queries in a browser tab without installing anything. I also check
the handed-in answers from scripts.

Two parts:

- **The engine** (`src/engine.js`, plus whatever modules it needs next to it): an
  in-memory SQL database written here, in plain JavaScript. No DOM, no dependencies,
  no WebAssembly, no database library underneath. It has to run under bun as well as
  in the browser, because my scripts import it directly. How I call it is in
  [docs/ENGINE-API.md](docs/ENGINE-API.md); please keep to that, my scripts are
  written against it.
- **The app** (`index.html`): a box to type SQL into, a run button, the results as
  tables (and the error when a statement fails), a sidebar that lists the tables with
  their columns, and a button that loads the sample database. It doesn't have to be
  pretty.

Plain ES modules, no frameworks, no build step, nothing to install.

The engine should behave like SQLite. The exercises and their answer keys were made
with real SQLite databases, and what a query returns here has to match what it
returns there. So when in doubt, do what SQLite does.

## What is here

```
docs/ENGINE-API.md     how the engine is called
scripts/smoke.js       how my scripts use it (bun scripts/smoke.js)
samples/shop.sql       the sample database of the first exercise set
```

Everything else is yours to write.
