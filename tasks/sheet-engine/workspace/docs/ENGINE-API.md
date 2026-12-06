# Engine API

How my scripts call the engine. The app should go through the same calls.

This file only says how things are passed in and out. What the sheet *does* with
them is what Excel and Google Sheets do.

```js
import { createSheet, loadSheet } from "../src/engine.js";

const sheet = createSheet();      // a new, empty sheet
```

One sheet per object: columns `A` to `ZZ`, rows `1` to `10000`. No formatting, no
second sheet.

## Addresses

| what     | how it is written          |
|----------|----------------------------|
| a cell   | `"B7"`                     |
| a range  | `"A1:C10"` (a single cell is a range too: `"B7"`) |
| a column | `"C"`                      |
| a row    | a number, starting at 1    |

## Cells

```js
sheet.set(cell, input)
sheet.get(cell)
sheet.getInput(cell)
```

`input` is always a string: exactly what would be typed into the cell. `""` empties
the cell.

`get` returns the cell's value as

| the value is      | `get` returns                                    |
|-------------------|--------------------------------------------------|
| a number          | a JS number                                      |
| text              | a JS string                                      |
| true / false      | a JS boolean                                     |
| an error          | its usual string: `"#DIV/0!"`, `"#VALUE!"`, `"#REF!"`, `"#NAME?"`, `"#N/A"`, `"#NUM!"` |
| nothing (empty)   | `null`                                           |

A cell that is part of a circular reference reads as `"#CIRC!"`.

`getInput` returns what the formula bar shows for the cell: a formula with its `=`,
otherwise what was typed, `""` for an empty cell.

## Rows and columns

```js
sheet.insertRows(row, count = 1)    // new rows above `row`
sheet.deleteRows(row, count = 1)    // `count` rows, starting at `row`
sheet.insertCols(col, count = 1)    // new columns left of `col`
sheet.deleteCols(col, count = 1)
```

## Clipboard

```js
sheet.copy(range)
sheet.cut(range)
sheet.paste(target)    // target: the top-left cell, or the range that is selected when pasting
```

## Sort

```js
sheet.sort(range, col, order = "asc")    // sorts the rows of `range` by column `col`; "asc" or "desc"
```

## Undo

```js
sheet.undo()    // true if something was undone, false if there was nothing to undo
sheet.redo()    // same for redo
```

Each call in this file that changes the sheet is one user action.

## CSV

```js
sheet.toCSV()            // a string: the values (not the formulas) from A1 to the last used row and column
sheet.importCSV(text)    // replaces what is in the sheet; every field goes in as if it had been typed into its cell
```

## Save and load

```js
const saved = sheet.save();        // a string, in whatever format you like
const again = loadSheet(saved);    // a new sheet with everything back
```
