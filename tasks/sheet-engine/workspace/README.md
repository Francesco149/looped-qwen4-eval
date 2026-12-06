# sheet

A small spreadsheet of my own. I keep the household budget and the club's books in
spreadsheets, and I generate and check a lot of sheets from scripts. I'm tired of
starting an office suite for either.

Two parts:

- **The engine** (`src/engine.js`): cells, formulas, recalculation and every operation
  that changes the sheet. No DOM, no dependencies. It has to run under bun and node
  as well as in the browser, because my scripts import it directly. How I call it is in
  [docs/ENGINE-API.md](docs/ENGINE-API.md); please keep to that, my scripts are
  written against it.
- **The app** (`index.html`): a grid with a formula bar on top of the engine. Arrow
  keys, Enter and Tab to move around, type to edit, the usual shortcuts for copy, cut,
  paste, undo and redo, and some way to insert and delete rows and columns, sort,
  import and export CSV, and save and load. It doesn't have to be pretty.

Plain ES modules, no frameworks, no build step, nothing to install.

Formulas should do what Excel and Google Sheets do. I move sheets back and forth
between them and this, so when in doubt, do what they do.

## What is here

```
docs/ENGINE-API.md     how the engine is called
scripts/smoke.js       how my scripts use it (bun scripts/smoke.js)
samples/budget.csv     one of my sheets
```

Everything else is yours to write.
