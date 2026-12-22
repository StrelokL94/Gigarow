# Gigarow – a free spreadsheet for huge CSV files

Gigarow opens CSV/TSV/Parquet files with hundreds of millions of rows, lets you edit them like a
spreadsheet with Excel-style formulas, filters, pivots and charts, and runs every heavy operation on all CPU
cores (Polars engine). Your data never leaves your PC.

Free and open source under the [MIT licence](LICENSE). Windows is the main platform; it also runs from
source on Linux and macOS.

## Download
Get `Gigarow-<version>-Setup.exe` from the **Releases** page of this repository and run it.
No account, no trial, no internet connection needed.

## Run from source
```
pip install -r requirements.txt
python Gigarow.py [file.csv]
```
Windows shortcut: `run_windows.bat` (creates a virtual environment the first time).
Python 3.10 – 3.13.

## Features
- **Files of any size.** Files that fit in memory load into RAM for instant editing. Bigger files open in
  **large-file mode**: the data stays on disk (a Parquet copy in the cache folder) and only what is on
  screen is read. Tested with a 3 GB / 70-million-row CSV: opening used 0.4 GB of RAM, sorting all rows
  used under 1 GB with 2 GB free, saving 0.3 GB.
- Welcome screen: Open, **1-million-row sample data**, recent files; nothing is reopened automatically
- **Office-style interface**: ribbon (Home, Insert, Formulas, Data, View, Help), Excel-style formula bar with
  name box, ✕ ✓ ƒx buttons, sheet tabs, status bar with Average/Count/Sum and zoom, splash screen, light/dark theme
- Custom grid that scrolls through any number of rows: Excel selection (Shift/Ctrl+arrows, Ctrl+Space,
  Shift+Space, Ctrl+A), column resize / auto-fit, number formats (number, currency, percent, decimals)
- **Excel-style formulas in cells**: relative/absolute references (F4), point mode (click cells while typing a
  formula), coloured reference highlights, function autocomplete + argument tips, Insert Function dialog
- **Fill handle** (drag or double-click), Ctrl+D / Ctrl+R / Ctrl+Enter, series (numbers, dates, months,
  weekdays, Item 1…), copy/paste that adjusts references, paste values, AutoSum, undo/redo
- 190+ Excel functions (lookups with match modes, UNIQUE/SORT/FILTER lists, TEXT formats, finance, statistics), all of them working across sheets (`Sheet2!A:A`, `Sheet2!C5`, `Sheet2!A1:C9`), live **formula columns**, single-cell formulas
- **Lists several columns wide** like Excel 365: `=UNIQUE(A:B)`, `=SORT(A:C,2,-1)`, TRANSPOSE, CHOOSECOLS, CHOOSEROWS, HSTACK, VSTACK
- Formulas **follow** inserted, deleted, moved and renamed rows and columns, also those of other sheets, and renamed sheets; undo puts them back
- **Lookup indexes**: many XLOOKUP / MATCH cells into the same big column reuse one index (milliseconds per cell)
- **Background calculation**: a heavy formula on a big sheet does not lock the window; other sheets stay usable
- **Excel-style AutoFilter**: ▾ button on every column header with sort, value check boxes (search, Select all,
  Blanks), Text / Number / Date filters (contains, begins with, between, Top 10, above average, this month…),
  filters on several columns combined; Advanced filter with a formula
- **Get Data** like Excel: Text/CSV import with preview (file origin, delimiter, type detection), Excel workbook
  navigator, combine all files of a folder, JSON, Parquet, SQLite, **PostgreSQL / MySQL / MariaDB / SQL Server
  built in (no driver to install; big results stream to disk)**, other databases via ODBC (table navigator or SQL
  query), web (CSV/Excel/JSON files or the tables of a web page; Google Drive / Dropbox / OneDrive share links),
  cloud storage (`s3://`, `gs://`, `az://` CSV and Parquet), clipboard;
  Recent sources and **Refresh** (Alt+F5) to reload a sheet's source
- **Queries like Power Query**: the **Applied steps** panel shows the source and every recorded step – click a step
  to preview the data at that point, edit, rename, reorder or delete steps, change the source, then apply; big files
  replay all steps in one pass. **Refresh all** (Ctrl+Alt+F5) in dependency order; sheets can **reference** other
  sheets, **append** several sheets and **merge** with another sheet as refreshable steps; **parameters** such as
  `{Folder}` or `{Year}` in sources; folders refresh by reading only new or changed files; databases can fetch
  **only new rows**; values a type change cannot convert are kept aside (**Conversion errors**); a short
  **change report** after each refresh; **automatic refresh** when the source changes or every N minutes;
  **column quality bars** under the headers
- **Project files (.gigarow)**: all open sheets with formulas, filters, sorting, number formats, column widths,
  conditional formatting, frozen and hidden columns; **auto-save every 4 minutes and crash recovery**;
  big files show their first rows at once while the rest loads
- **Conditional formatting**: highlight rules, top/bottom, above/below average, duplicates, data bars, colour
  scales, custom formulas, rules manager
- **Freeze panes** (rows and columns), hide/unhide rows (Ctrl+9) and columns (Ctrl+0)
- **Cell formatting** (bold, italic, underline, colours, alignment – with undo, kept in project files and
  exported to .xlsx), **data validation** (dropdown lists, whole / decimal numbers, text length) and
  **Flash Fill** (Ctrl+E)
- **Tables**: Format as table (Ctrl+T) with a name and colour style, banded rows; saved as a real Excel table in .xlsx
  (up to 300,000 rows); Excel tables are found when you open a workbook and can open as their own tabs;
  structured references such as `Sales[Price]` in formulas
- **Customizable ribbon**: Quick Access Toolbar, your own tabs and groups, hide tabs (File ▸ Customize the ribbon)
- **Filter by a list of values**: paste copied cells into a column's filter menu to keep only those rows
- Ctrl+click to select several separate ranges; Excel keyboard shortcuts (F5, F12, Ctrl+arrows, Ctrl+;, …)
- **Data cleaning**: trim / clean spaces, UPPER / lower / Proper, fill empty cells (from above or a value),
  split column, merge columns, remove empty rows, **fix similar spellings** (Madrid / madrid / Madird)
- **Column profile** panel: blanks, distinct values, statistics, most frequent values, histogram
- **PivotTable designer** (drag fields to Rows / Columns / Values, grand totals, pivot chart)
- **Compare two sheets** (added / removed / changed rows by key), **SQL queries** across open sheets,
  duplicates (highlight, show only, remove)
- More formulas: UNIQUE, SORT, FILTER, SEQUENCE, XLOOKUP/VLOOKUP into other open sheets, SWITCH, CHOOSE, RANK,
  TEXTBEFORE, TEXTAFTER
- **Scheduled recipes**: run a recipe on a file or folder every day/week/month through Windows Task Scheduler
  (`Gigarow.exe --run-recipe r.json --input folder --output result_{date}.xlsx`)
- **PDF export and printing**, keyboard-shortcut cheat sheet with custom shortcuts, first-run tour,
  Send feedback (opens a GitHub issue with diagnostics)
- Sort, find/replace, remove duplicates, group by, **charts** (bar, line, pie, scatter, PNG export)
- Merge with another file (XLOOKUP for whole files), column statistics, type conversion
- **Recipes**: every column/filter/sort step is recorded; save it and replay it on next month's file
- **Excel**: open .xlsx/.xls/.ods (every sheet as a tab); save as .xlsx (split over several sheets past 1,048,576 rows)
- Auto-detects separator and encoding (UTF-8 / UTF-16 / Windows-1252); codes such as 01234 keep their leading zeros; rows with more values than the header keep them all; saves CSV, "CSV for Excel", TSV, Parquet, XLSX
- Light and dark theme
- Settings: language, theme, decimal sign (is 1,234 a thousand or a decimal?), order of day and month (is 01/02/2024 in January or in February?), CPU threads, when to use large-file mode, cache folder
- Crash dialog with "Copy details", log files, optional daily update check

### Speed
Big CSV files are converted to a temporary Parquet copy when opened (it is deleted when you close the file),
so scrolling, sorting and filtering then work on the copy. Opening is limited by CSV parsing speed. A user
reported about 40 s for a 5 GB file; a 2-core cloud test machine converts about 190 MB/s. These are single
measurements, not a formal benchmark: your times depend on the disk, the CPU and the number of columns.
Please add your own numbers (CPU, disk, file size, seconds) in an issue or a pull request. The status bar
shows how long each big file took to open. Excel itself cannot open files over 1,048,576 rows.

### Large-file mode in detail
| What | Memory | Notes |
|---|---|---|
| Open (converts to a temporary copy, deleted when the file is closed) | ~0.4 GB | needs free disk ≈ 30–80% of the CSV size |
| Scroll, jump, edit cells | ~0.1 GB | edits shown at once |
| Filter, group by, statistics, find, save | < 1 GB | streaming over the disk copy |
| Sort | ~1/8 of free RAM | external sort on disk; any file size |
| Formula columns | ~0.1 GB | totals such as `SUM()` are computed once; press **F9** to recalculate after edits |
| Delete/insert rows, dedupe, merge | streaming rewrite | takes about as long as saving |

Undo keeps the last 3 steps in this mode (each can be a copy of the data on disk). Temporary copies are
deleted when the tab closes; leftovers of a crash are removed after a day.

## Build for Windows
Push a tag such as `v1.2.0` to GitHub. The workflow in `.github/workflows/build-windows.yml` runs the tests,
builds with PyInstaller, runs a self-test on the exe and attaches the results to the release:
- `Gigarow-<version>-Setup.exe` (Inno Setup, optional "Open with" for .csv/.tsv/.parquet)
- `Gigarow.msix` for the Microsoft Store (fill in the Partner Center identity in `packaging/msix/AppxManifest.xml` first)

On your own PC: double-click `build_exe_windows.bat` (it finds or installs a suitable Python, builds the
program into `dist\Gigarow` and makes the installer if Inno Setup is installed). By hand:
`pip install -r requirements-dev.txt`, `pyinstaller packaging/Gigarow.spec --noconfirm`, then
`iscc packaging\installer.iss`.

The build is one folder (not one file) on purpose: the Qt DLLs stay replaceable, as the LGPL requires.
Licence texts of the libraries are in `licenses/` and `THIRD_PARTY_NOTICES.txt`; both are shipped.

Set the project's GitHub address in `version.py` (`WEBSITE`) and `packaging/installer.iss` (`AppURL`):
Help ▸ Send feedback and the crash dialog point people to its Issues page.

## Tests
`python -m pytest -q` – formulas (checked against Excel's results, empty cells included), editing,
sort/filter, save/load, Spanish CSVs, large-file mode matched result-for-result against the in-memory mode,
Get Data, Excel files, recipes, translations. `python Gigarow.py --selftest` runs the GUI self-test used in CI.

## Contributing
Bug reports and pull requests are welcome. Please open an issue first for bigger changes, and run the
tests before sending a pull request.

## Files
| File | What it is |
|---|---|
| `Gigarow.py` | launcher (uses all CPU cores) |
| `app.py` | main window, dialogs |
| `grid.py` | the spreadsheet grid |
| `engine.py` | data engine (no GUI) |
| `formula.py` | Excel-formula → Polars compiler |
| `cellrefs.py`, `sheetlinks.py` | references that follow rows, columns and sheets |
| `largefile.py` | large-file mode (disk-backed data, external sort) |
| `getdata.py` | Get Data (CSV, Excel, folder, JSON, databases, web, clipboard) |
| `autofilter.py` | Excel-style column filters |
| `analysis.py`, `tools_ui.py` | profile, pivot, compare, SQL, cleaning tools |
| `charts.py` | chart dialog |
| `excel_io.py` | Excel import/export |
| `project.py` | .gigarow project files |
| `recipes.py`, `batch.py` | record and replay steps, scheduled runs |
| `crash.py` | logging and crash dialog |
| `version.py` | name, version, URLs |
| `packaging/` | PyInstaller spec, Inno Setup script, MSIX manifest |

## Memory
In-memory mode needs about 1.5–2× the CSV size in RAM. The program offers large-file mode automatically
when a file may not fit (or always above a size you choose in Settings).
