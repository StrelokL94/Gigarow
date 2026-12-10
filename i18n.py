"""Interface language (English / Spanish).

tr(text) translates a whole English UI string; untr(text) maps a translated choice back to English
so program logic can keep comparing with the English values. Windows and dialogs are translated
automatically when they are shown (see Translator), so most code passes English strings unchanged.
"""
from __future__ import annotations

import re

LANG = "en"

ES = {
    # menus
    "&File": "&Archivo", "&Edit": "&Edición", "&Data": "&Datos", "&Columns": "&Columnas", "&Rows": "&Filas",
    "&Help": "A&yuda", "Open recent": "Abrir reciente", "Main": "Principal",
    # actions
    "New sheet": "Hoja nueva", "Open…": "Abrir…", "Open with options…": "Abrir con opciones…",
    "Save": "Guardar", "Save as…": "Guardar como…", "Export filtered rows…": "Exportar filas filtradas…",
    "Close tab": "Cerrar pestaña", "Exit": "Salir", "Undo": "Deshacer", "Redo": "Rehacer", "Copy": "Copiar",
    "Paste": "Pegar", "Clear contents": "Borrar contenido", "Fill down": "Rellenar hacia abajo",
    "Find…": "Buscar…", "Replace…": "Reemplazar…", "Go to row…": "Ir a la fila…", "Go to…": "Ir a…", "Go to": "Ir a", "Reference (C1500, A1:C20, 250000 or F):": "Referencia (C1500, A1:C20, 250000 o F):", "Sort A → Z": "Ordenar A → Z",
    "Sort Z → A": "Ordenar Z → A", "Custom sort…": "Orden personalizado…", "Filter…": "Filtrar…",
    "Filter this column…": "Filtrar esta columna…", "Filter by selected cell's value": "Filtrar por el valor de la celda",
    "Clear sort && filter": "Quitar orden y filtro", "Remove duplicates…": "Quitar duplicados…",
    "Group by / Pivot table…": "Agrupar / Tabla dinámica…", "Merge with another file…": "Combinar con otro archivo…",
    "Column statistics": "Estadísticas de la columna", "New formula column…": "Nueva columna con fórmula…",
    "Edit formula of column…": "Editar fórmula de la columna…", "Insert empty column": "Insertar columna vacía",
    "Rename column…": "Cambiar nombre de columna…", "Change type…": "Cambiar tipo…",
    "Convert formula to values": "Convertir fórmula en valores", "Delete column(s)": "Eliminar columna(s)",
    "Move column left": "Mover columna a la izquierda", "Move column right": "Mover columna a la derecha",
    "Insert row": "Insertar fila", "Delete selected rows": "Eliminar filas seleccionadas",
    "Formula reference": "Referencia de fórmulas", "About": "Acerca de", "Chart…": "Gráfico…",
    "Recalculate formulas": "Recalcular fórmulas", "Recorded steps / save recipe…": "Pasos grabados / guardar receta…",
    "Apply recipe…": "Aplicar receta…",
    "Open sample data (1M rows)": "Abrir datos de ejemplo (1M filas)",
    "Check for updates": "Buscar actualizaciones", "Open log folder": "Abrir carpeta de registros",
    "Third-party licences": "Licencias de terceros", "Settings…": "Configuración…",
    # toolbar-length labels and general
    "Open": "Abrir", "Filter": "Filtrar", "Chart": "Gráfico", "Find": "Buscar", "Close": "Cerrar",
    "Cancel": "Cancelar", "OK": "Aceptar", "Preview": "Vista previa", "Browse…": "Examinar…", "Merge": "Combinar",
    "Sort": "Ordenar", "Calculate": "Calcular", "Draw": "Dibujar", "Save PNG…": "Guardar PNG…",
    "Count": "Contar",
    # welcome
    "Open a file…": "Abrir un archivo…", "Try 1 million sample rows": "Probar con 1 millón de filas de ejemplo",
    "(none yet)": "(ninguno todavía)", "Tip: you can also drag a file onto this window.":
        "Consejo: también puedes arrastrar un archivo a esta ventana.",
    "Open a CSV file (Ctrl+O) or drop it on the window.": "Abre un archivo CSV (Ctrl+O) o arrástralo a la ventana.",
    "Go to: C1500": "Ir a: C1500",
    # formula dialog
    "Formula column": "Columna con fórmula", "Column name:": "Nombre de la columna:", "Formula:": "Fórmula:",
    "Replace the existing column if it has this name": "Reemplazar la columna existente si tiene este nombre",
    "Columns:": "Columnas:", "Insert column ↓": "Insertar columna ↓", "Create column": "Crear columna",
    "The formula is computed for every row at once using all CPU cores, and recalculates when you edit the data.":
        "La fórmula se calcula para todas las filas a la vez con todos los núcleos y se recalcula al editar los datos.",
    # filter
    "Filter rows": "Filtrar filas", "<b>Quick condition</b>": "<b>Condición rápida</b>",
    "Add (AND)": "Añadir (Y)", "Add (OR)": "Añadir (O)", "Apply filter": "Aplicar filtro",
    "<b>Filter formula</b> – rows where it is TRUE are shown (e.g. <code>=AND([City]=\"Madrid\", [Price]&gt;100)</code>)":
        "<b>Fórmula de filtro</b>: se muestran las filas donde es VERDADERO (p. ej. "
        "<code>=Y([Ciudad]=\"Madrid\"; [Precio]&gt;100)</code>)",
    "equals": "es igual a", "does not equal": "no es igual a", "greater than": "mayor que",
    "greater or equal": "mayor o igual que", "less than": "menor que", "less or equal": "menor o igual que",
    "contains": "contiene", "does not contain": "no contiene", "begins with": "empieza por", "ends with": "termina en",
    "is empty": "está vacía", "is not empty": "no está vacía",
    # sort
    "Sort by": "Ordenar por", "then by": "luego por", "(none)": "(ninguna)",
    "A → Z / smallest first": "A → Z / de menor a mayor", "Z → A / largest first": "Z → A / de mayor a menor",
    # group
    "Group by / Pivot table": "Agrupar / Tabla dinámica", "<b>Group rows by</b> (tick one or more):":
        "<b>Agrupar filas por</b> (marca una o varias):",
    "Pivot: spread values of this column\ninto columns (optional):":
        "Tabla dinámica: repartir los valores de esta\ncolumna en columnas (opcional):",
    "<b>Calculate</b>:": "<b>Calcular</b>:", "Column": "Columna", "Function": "Función", "+ Add": "+ Añadir",
    "− Remove": "− Quitar", "The result opens in a new tab.\nOnly rows passing the current filter are used.":
        "El resultado se abre en una pestaña nueva.\nSolo se usan las filas que pasan el filtro actual.",
    "(number of rows)": "(número de filas)", "Sum": "Suma", "Average": "Promedio", "Count distinct": "Contar distintos",
    "Min": "Mín", "Max": "Máx", "Median": "Mediana", "Std dev": "Desv. típica", "First": "Primero", "Last": "Último",
    # join
    "Merge with another file (like XLOOKUP / VLOOKUP for whole files)":
        "Combinar con otro archivo (como BUSCARX / BUSCARV para archivos enteros)",
    "Other file:": "Otro archivo:", "Other file": "Otro archivo", "Key column in this sheet:": "Columna clave en esta hoja:",
    "Key column in other file:": "Columna clave en el otro archivo:", "Type:": "Tipo:",
    "Left – keep every row of this sheet": "Izquierda: conservar todas las filas de esta hoja",
    "Inner – only rows that match": "Interna: solo las filas que coinciden",
    "Full – all rows from both files": "Completa: todas las filas de ambos archivos",
    "Semi – keep rows that have a match (no new columns)": "Semi: conservar filas con coincidencia (sin columnas nuevas)",
    "Anti – keep rows WITHOUT a match": "Anti: conservar filas SIN coincidencia",
    # find
    "Find and replace": "Buscar y reemplazar", "Find:": "Buscar:", "Replace with:": "Reemplazar por:",
    "Match case": "Coincidir mayúsculas", "Match entire cell": "Celda completa", "All columns": "Todas las columnas",
    "Selected columns": "Columnas seleccionadas", "Find next": "Buscar siguiente", "Replace all": "Reemplazar todo",
    "Not found.": "No encontrado.",
    # open options
    "Open with options": "Abrir con opciones", "Auto-detect": "Detectar automáticamente", "Comma ,": "Coma ,",
    "Semicolon ;": "Punto y coma ;", "Tab": "Tabulador", "Pipe |": "Barra vertical |",
    "First row contains column names": "La primera fila contiene los nombres de columna",
    "Load every column as text (safest for messy files)": "Cargar todo como texto (más seguro para archivos desordenados)",
    "Windows-1252 / Latin-1 (Spanish Excel)": "Windows-1252 / Latin-1 (Excel en español)",
    "Numbers use decimal comma (1234,56)": "Los números usan coma decimal (1234,56)",
    "Large-file mode: keep the data on disk (for files bigger than memory)":
        "Modo archivo grande: mantener los datos en disco (para archivos mayores que la memoria)",
    "Separator:": "Separador:", "Encoding:": "Codificación:", "Choose file…": "Elegir archivo…",
    # large file prompt
    "Large-file mode (recommended)": "Modo archivo grande (recomendado)", "Load into memory": "Cargar en memoria",
    "Large-file mode keeps the data on disk and only reads what you look at, so it works with files of any size. "
    "Formulas recalculate when you press F9, and some steps take as long as a save.\n\n"
    "Loading into memory is faster to use, but may make this PC very slow.":
        "El modo archivo grande mantiene los datos en disco y solo lee lo que estás viendo, así que funciona con "
        "archivos de cualquier tamaño. Las fórmulas se recalculan al pulsar F9 y algunos pasos tardan lo mismo que "
        "guardar.\n\nCargar en memoria es más rápido de usar, pero puede ralentizar mucho este equipo.",
    "Preparing large-file mode (first time only)": "Preparando el modo archivo grande (solo la primera vez)",
    "Loading": "Cargando",
    "Free and open source.": "Libre y de código abierto.",
    # settings
    "Settings": "Configuración", "Language:": "Idioma:", "Theme:": "Tema:", "CPU threads:": "Hilos de CPU:",
    "Large-file mode:": "Modo archivo grande:", "Cache folder:": "Carpeta de caché:", "System language": "Idioma del sistema",
    "Light": "Claro", "Dark": "Oscuro", "Ask when a file may not fit in memory": "Preguntar si un archivo puede no caber en memoria",
    "Always for files over 1 GB": "Siempre para archivos de más de 1 GB",
    "Always for files over 2 GB": "Siempre para archivos de más de 2 GB",
    "Always for files over 5 GB": "Siempre para archivos de más de 5 GB",
    "Default (local app data folder)": "Predeterminada (carpeta local de la aplicación)",
    "Delete cached copies": "Borrar copias en caché", "Check for updates once a day": "Buscar actualizaciones una vez al día",
    "Reopen the files that were open when I closed the program": "Volver a abrir los archivos abiertos al cerrar el programa",
    "Language, CPU threads and cache folder apply after restarting the program.":
        "El idioma, los hilos de CPU y la carpeta de caché se aplican al reiniciar el programa.",
    "Cache folder (needs free space about the size of your files)":
        "Carpeta de caché (necesita espacio libre similar al tamaño de tus archivos)",
    # recipes
    "Recipe – recorded steps": "Receta: pasos grabados", "Save recipe…": "Guardar receta…", "Clear list": "Vaciar lista",
    "(nothing recorded yet)": "(todavía no hay nada grabado)", "Save recipe": "Guardar receta", "Apply recipe": "Aplicar receta",
    "Every change you make to columns, filters and sorting is recorded. Save it as a recipe and apply it to next "
    "month's file with Data ▸ Apply recipe.\nCell edits and row deletions are not recorded (they depend on the exact rows).":
        "Cada cambio en columnas, filtros y orden queda grabado. Guárdalo como receta y aplícalo al archivo del mes "
        "siguiente con Datos ▸ Aplicar receta.\nLas ediciones de celdas y las filas eliminadas no se graban (dependen "
        "de las filas exactas).",
    # chart
    "Type": "Tipo", "X / categories": "X / categorías", "Values": "Valores", "as": "como", "Bar": "Barras",
    "Line": "Líneas", "Pie": "Circular", "Scatter": "Dispersión", "Save chart": "Guardar gráfico",
    "Only rows passing the current filter are used.": "Solo se usan las filas que pasan el filtro actual.",
    "A scatter chart needs a numeric Values column.": "Un gráfico de dispersión necesita una columna numérica en Valores.",
    "PNG image (*.png)": "Imagen PNG (*.png)",
    # types
    "Text": "Texto", "Integer": "Entero", "Decimal": "Decimal", "Decimal (comma: 1.234,56)": "Decimal (coma: 1.234,56)",
    "Date": "Fecha", "Datetime": "Fecha y hora", "Boolean": "Lógico", "Change type": "Cambiar tipo",
    # dialogs / messages
    "Rename column": "Cambiar nombre de columna", "Insert column": "Insertar columna",
    "Name of the new column:": "Nombre de la columna nueva:", "Go to row": "Ir a la fila",
    "Remove duplicates": "Quitar duplicados", "This workbook has no data.": "Este libro no tiene datos.",
    "Not enough memory (RAM) for this operation.": "No hay memoria (RAM) suficiente para esta operación.",
    "Type a cell like C1500, a row number like 250000, or a column letter like F.":
        "Escribe una celda como C1500, un número de fila como 250000 o una letra de columna como F.",
    "Remove rows that are exact duplicates (all columns equal)?\n\n(Tip: select column headers first to compare only those columns.)":
        "¿Quitar las filas que son duplicados exactos (todas las columnas iguales)?\n\n(Consejo: selecciona "
        "primero los encabezados para comparar solo esas columnas.)",
    "Row added at the end (sorting/filter is active).": "Fila añadida al final (hay un orden o filtro activo).",
    "Row added at the end (large-file mode).": "Fila añadida al final (modo archivo grande).",
    "Formula column – edit with Formulas ▸ Edit formula of column":
        "Columna con fórmula: edítala con Fórmulas ▸ Editar fórmula de la columna",
    "Checking for updates…": "Buscando actualizaciones…", "THIRD_PARTY_NOTICES.txt is missing.": "Falta THIRD_PARTY_NOTICES.txt.",
    "Excel workbook": "Libro de Excel",
    # progress
    "Searching…": "Buscando…", "in memory": "en memoria",
    "large-file mode": "modo de archivos grandes",
    "Select at most 50,000 rows for a table, or select a single cell to make the whole sheet a table.": "Selecciona como máximo 50.000 filas para una tabla, o una sola celda para que toda la hoja sea una tabla.", "Tables": "Tablas", "Format as table": "Dar formato como tabla", "Format as\ntable": "Dar formato\ncomo tabla",
    "Table name…": "Nombre de tabla…", "Table name": "Nombre de tabla", "Table name:": "Nombre de la tabla:", "Banded rows": "Filas con bandas",
    "Remove table": "Quitar tabla", "Blue": "Azul", "Orange": "Naranja", "Gray": "Gris", "Gold": "Dorado", "Light blue": "Azul claro", "Green": "Verde",
    "Excel tables": "Tablas de Excel", "Open the tables": "Abrir las tablas", "Open whole sheets": "Abrir hojas completas",
    "Open each table as its own tab, or open the whole sheets?": "¿Abrir cada tabla en su propia pestaña o abrir las hojas completas?",
    "The tables of this workbook could not be read.": "No se pudieron leer las tablas de este libro.",
    "The table name cannot be empty.": "El nombre de la tabla no puede estar vacío.", "The table name is too long.": "El nombre de la tabla es demasiado largo.",
    "Use letters, digits, underscores and dots, starting with a letter or underscore (no spaces).": "Usa letras, dígitos, guiones bajos y puntos, empezando por una letra o guion bajo (sin espacios).",
    "The name looks like a cell reference. Choose another one.": "El nombre parece una referencia de celda. Elige otro.",
    "Another sheet already has a table with that name.": "Otra hoja ya tiene una tabla con ese nombre.",
    "Customize the ribbon…": "Personalizar la cinta…", "Customize the ribbon": "Personalizar la cinta", "Collapse the ribbon": "Contraer la cinta",
    "Pick commands on the left and add them to the Quick Access Toolbar or to your own tabs on the right.": "Elige comandos a la izquierda y añádelos a la barra de acceso rápido o a tus propias pestañas a la derecha.",
    "Commands": "Comandos", "Your ribbon": "Tu cinta", "Quick Access Toolbar": "Barra de acceso rápido",
    "Add →": "Añadir →", "← Remove": "← Quitar", "▲ Up": "▲ Subir", "▼ Down": "▼ Bajar", "New tab": "Nueva pestaña", "New group": "Nuevo grupo",
    "Rename": "Cambiar nombre", "Reset all": "Restablecer todo", "Show these tabs:": "Mostrar estas pestañas:", "Tab name:": "Nombre de la pestaña:",
    "Group name:": "Nombre del grupo:", "Name:": "Nombre:", "My tab": "Mi pestaña", "Group": "Grupo", "(group)": "(grupo)",
    "Format as table (Ctrl+T)": "Dar formato como tabla (Ctrl+T)", "Hide rows": "Ocultar filas", "Unhide rows": "Mostrar filas", "Unhide all rows": "Mostrar todas las filas", "Hidden rows": "Filas ocultas", "At least one row must stay visible.": "Debe quedar al menos una fila visible.",
    "Too many separate hidden rows. Hide fewer scattered rows, or use a filter instead.": "Demasiadas filas ocultas por separado. Oculta menos filas sueltas o usa un filtro.",
    "Hide / unhide rows": "Ocultar / mostrar filas", "Format as table": "Dar formato como tabla", "Flash Fill: fill the column from the examples above": "Relleno rápido: rellena la columna a partir de los ejemplos de arriba", "Flash Fill": "Relleno rápido", "Flash Fill…": "Relleno rápido…",
    "Type the wanted result in the first cell(s) of the column, then press Ctrl+E on the next cell.": "Escribe el resultado deseado en la(s) primera(s) celda(s) de la columna y pulsa Ctrl+E en la siguiente.",
    "Type the wanted result in the cell above first (and a second one if the pattern is unclear), then press Ctrl+E.": "Escribe primero el resultado deseado en la celda de arriba (y en una segunda si el patrón no está claro) y pulsa Ctrl+E.",
    "Flash Fill could not find a pattern. Type one or two more examples above and try again.": "El relleno rápido no encontró un patrón. Escribe uno o dos ejemplos más arriba e inténtalo de nuevo.",
    "Nothing to fill below.": "No hay nada que rellenar debajo.", "Counting…": "Contando…", "Replacing…": "Reemplazando…", "Sorting…": "Ordenando…",
    "Filtering…": "Filtrando…", "Clearing…": "Quitando…", "Removing duplicates…": "Quitando duplicados…",
    "Grouping…": "Agrupando…", "Merging files…": "Combinando archivos…", "Computing statistics…": "Calculando estadísticas…",
    "Adding column…": "Añadiendo columna…", "Renaming…": "Cambiando nombre…", "Converting…": "Convirtiendo…",
    "Deleting columns…": "Eliminando columnas…", "Inserting row…": "Insertando fila…", "Deleting rows…": "Eliminando filas…",
    "Recalculating formulas…": "Recalculando fórmulas…", "Applying recipe…": "Aplicando receta…",
    "Preparing chart…": "Preparando gráfico…", "Generating 1,000,000 sample rows…": "Generando 1.000.000 de filas de ejemplo…",
    # stats
    "Rows": "Filas", "Non-empty": "No vacías", "Empty": "Vacías", "Distinct values": "Valores distintos",
    "25th percentile": "Percentil 25", "75th percentile": "Percentil 75", "Average length": "Longitud media",
    "Most frequent values": "Valores más frecuentes", "(empty)": "(vacío)",
    # recipe descriptions
    "Clear sort and filter": "Quitar el orden y el filtro", "Remove duplicate rows": "Quitar filas duplicadas",
    "Remove filter": "Quitar filtro", "Remove sorting": "Quitar orden",
    # engine / formula errors
    "Empty formula": "Fórmula vacía", "A formula column cannot refer to itself": "Una columna con fórmula no puede referirse a sí misma",
    "Column name is empty": "El nombre de la columna está vacío", "Convert the formula column to values first.":
        "Convierte primero la columna con fórmula en valores.", "This file is not a recipe.": "Este archivo no es una receta.",
    "Formula ends unexpectedly": "La fórmula termina de forma inesperada",
}

PATTERNS = [
    (r"⚙ (\d+) CPU threads · Polars pool (\d+)", r"⚙ \1 hilos de CPU · Polars \2"),
    (r"([\d,]+) rows \(filtered from ([\d,]+)\) × ([\d,]+) columns", r"\1 filas (filtradas de \2) × \3 columnas"),
    (r"([\d,]+) rows × ([\d,]+) columns", r"\1 filas × \2 columnas"),
    (r"Whole column (.*) → calculating…", r"Columna completa \1 → calculando…"),
    (r"Whole column (.*) → (.*)", r"Columna completa \1 → \2"),
    (r"Count: ([\d,]+)(.*)", r"Recuento: \1\2"),
    (r"(.*)\n(\d+) s – using all CPU cores", r"\1\n\2 s – usando todos los núcleos"),
    (r"Loading: (.*)", r"Cargando: \1"),
    (r"Preparing large-file mode \(first time only\): (.*)", r"Preparando el modo archivo grande (solo la primera vez): \1"),
    (r"Reading (.*)…", r"Leyendo \1…"), (r"Saving (.*)…", r"Guardando \1…"), (r"Sorting by (.*)…", r"Ordenando por \1…"),
    (r"Calculating (.*)…", r"Calculando \1…"),
    (r"Saved ([\d,]+) rows to (.*)", r"Guardadas \1 filas en \2"),
    (r"Found at row ([\d,]+), column (.*)", r"Encontrado en la fila \1, columna \2"),
    (r"([\d,]+) rows contain it \(in the current filter\)\.", r"\1 filas lo contienen (en el filtro actual)."),
    (r"Replaced in ([\d,]+) cells\.", r"Reemplazado en \1 celdas."),
    (r"([\d,]+) duplicate rows removed\.", r"\1 filas duplicadas eliminadas."),
    (r"Merged – ([\d,]+) rows now\.", r"Combinado: ahora hay \1 filas."),
    (r"Recipe applied: (\d+) steps\.", r"Receta aplicada: \1 pasos."), (r"Recipe saved: (.*)", r"Receta guardada: \1"),
    (r"Copied (\d+) × (\d+) cells \(visible page\)\.", r"Copiadas \1 × \2 celdas (página visible)."),
    (r"Delete ([\d,]+) row\(s\)\?", r"¿Eliminar \1 fila(s)?"), (r"Delete column\(s\): (.*)\?", r"¿Eliminar columna(s): \1?"),
    (r"'(.*)' has unsaved changes\. Close anyway\?", r"«\1» tiene cambios sin guardar. ¿Cerrar de todos modos?"),
    (r"Unsaved changes in:\n(.*)\n\nExit anyway\?", r"Cambios sin guardar en:\n\1\n\n¿Salir de todos modos?"),
    (r"New name for '(.*)':", r"Nuevo nombre para «\1»:"),
    (r"'(.*)' is now (.*)\.\nConvert to:", r"«\1» es ahora \2.\nConvertir a:"),
    (r"'(.*)' is not a formula column\. Use Formulas ▸ New formula column\.",
     r"«\1» no es una columna con fórmula. Usa Fórmulas ▸ Nueva columna con fórmula."),
    (r"Row \(1 – ([\d,]+)\):", r"Fila (1 – \1):"),
    (r"Apply these (\d+) steps to '(.*)'\?\n\n(.*)", r"¿Aplicar estos \1 pasos a «\2»?\n\n\3"),
    (r"Remove rows that repeat the values of the selected column\(s\):\n(.*)",
     r"Quitar las filas que repiten los valores de la(s) columna(s) seleccionada(s):\n\1"),
    (r"This file needs about (.*) GB of memory to load and (.*) GB is free\.",
     r"Este archivo necesita unos \1 GB de memoria para cargarse y hay \2 GB libres."),
    (r"Excel sheets hold 1,048,576 rows\. These ([\d,]+) rows will be split over (\d+) sheets\. Continue\?",
     r"Las hojas de Excel admiten 1.048.576 filas. Estas \1 filas se repartirán en \2 hojas. ¿Continuar?"),
    (r"([\d,]+) values could not be converted and are now empty\.\nUse Undo \(Ctrl\+Z\) if that is not what you wanted\.",
     r"\1 valores no se pudieron convertir y ahora están vacíos.\nUsa Deshacer (Ctrl+Z) si no era lo que querías."),
    (r"Cached copies: (.*) GB · free disk: (.*) GB", r"Copias en caché: \1 GB · disco libre: \2 GB"),
    (r"Cannot read the recipe:\n(.*)", r"No se puede leer la receta:\n\1"), (r"Cannot read that file:\n(.*)", r"No se puede leer el archivo:\n\1"),
    (r"File not found:\n(.*)", r"Archivo no encontrado:\n\1"),
    (r"Version (.*) is available \(you have (.*)\)\.\n\n(.*)\n\nOpen the download page\?",
     r"La versión \1 está disponible (tienes la \2).\n\n\3\n\n¿Abrir la página de descarga?"),
    (r"You have version (.*)\.\nVisit (.*) for news\.", r"Tienes la versión \1.\nVisita \2 para ver novedades."),
    (r"Summary of (.*)", r"Resumen de \1"), (r"Statistics – (.*)", r"Estadísticas – \1"),
    (r"Column '(.*)' already exists", r"La columna «\1» ya existe"),
    (r"Column '(.*)' does not exist\. Columns: (.*)", r"La columna «\1» no existe. Columnas: \2"),
    (r"Column '(.*)' is calculated by a formula\.\nUse Formulas ▸ Convert formula to values to edit it by hand\.",
     r"La columna «\1» se calcula con una fórmula.\nUsa Fórmulas ▸ Convertir fórmula en valores para editarla a mano."),
    (r"Cannot delete: formula column\(s\) (.*) use it\.", r"No se puede eliminar: la usan las columnas con fórmula \1."),
    (r"Unknown column \[(.*)\]", r"Columna desconocida [\1]"), (r"Unknown function (.*)\(\)", r"Función desconocida \1()"),
    (r"Unknown name '(.*)' \(use \[Column Name\] for columns\)", r"Nombre desconocido «\1» (usa [Nombre de columna] para columnas)"),
    (r"Unexpected character '(.*)' at position (\d+)", r"Carácter inesperado «\1» en la posición \2"),
    (r"Not enough free disk space for large-file mode: about (.*) GB needed in (.*)\.",
     r"No hay espacio libre suficiente para el modo archivo grande: se necesitan unos \1 GB en \2."),
    (r"Step (\d+) of (\d+) failed – (.*)", r"El paso \1 de \2 falló – \3"),
    (r"Some columns had mixed types, so everything was loaded as text \(change types with Data ▸ Change type\)\.(.*)",
     r"Algunas columnas tenían tipos mezclados, así que todo se cargó como texto (cambia los tipos con Datos ▸ Cambiar tipo).\1"),
    (r"(.*) rows would need (.*) Excel sheets\. Filter the data first, or save as CSV or Parquet\.",
     r"\1 filas necesitarían \2 hojas de Excel. Filtra antes los datos o guarda como CSV o Parquet."),
    (r"Sort by (.*)", r"Ordenar por \1"), (r"Filter (=.*)", r"Filtro \1"), (r"Rename column (.*) → (.*)", r"Cambiar nombre de \1 → \2"),
    (r"Formula column (.*?) (=.*)", r"Columna con fórmula \1 \2"), (r"Change type of (.*) to (.*)", r"Cambiar tipo de \1 a \2"),
    (r"Delete column\(s\) (.*)", r"Eliminar columna(s) \1"), (r"Insert empty column (.*)", r"Insertar columna vacía \1"),
    (r"Move column (.*) to position (\d+)", r"Mover columna \1 a la posición \2"),
    (r"Convert formula column (.*) to values", r"Convertir en valores la columna \1"),
    (r"Replace “(.*)” with “(.*)”", r"Reemplazar «\1» por «\2»"), (r"Remove duplicate rows \(by (.*)\)", r"Quitar filas duplicadas (por \1)"),
    (r"Merge with (.*) on (.*) = (.*) \((.*)\)", r"Combinar con \1 por \2 = \3 (\4)"),
]
_COMPILED = [(re.compile(p, re.S), r) for p, r in PATTERNS]
_REVERSE = {}


def set_language(code: str):
    global LANG
    LANG = "es" if (code or "").lower().startswith("es") else "en"
    _REVERSE.clear()
    if LANG == "es":
        _REVERSE.update({v: k for k, v in ES.items()})


def tr(text):
    if LANG != "es" or not isinstance(text, str) or not text:
        return text
    if text in ES:
        return ES[text]
    for pat, rep in _COMPILED:
        m = pat.fullmatch(text)
        if m:
            return pat.sub(rep, text, count=1)
    return text


def untr(text):
    """Translated choice → the English value the program uses."""
    return _REVERSE.get(text, text) if LANG == "es" else text


def install(app):
    """Translate Qt's own buttons and every window/dialog when it is shown."""
    if LANG != "es":
        return None
    from PySide6.QtCore import QEvent, QLibraryInfo, QObject, QTranslator
    from PySide6.QtWidgets import (QAbstractButton, QComboBox, QDialog, QGroupBox, QLabel, QLineEdit, QMenu,
                                   QTableWidget)

    qt = QTranslator(app)
    if qt.load("qtbase_es", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(qt)

    def translate_tree(w):
        w.setWindowTitle(tr(w.windowTitle()))
        for lb in w.findChildren(QLabel):
            lb.setText(tr(lb.text()))
        for b in w.findChildren(QAbstractButton):
            b.setText(tr(b.text()))
        for g in w.findChildren(QGroupBox):
            g.setTitle(tr(g.title()))
        for e in w.findChildren(QLineEdit):
            e.setPlaceholderText(tr(e.placeholderText()))
        for c in w.findChildren(QComboBox):
            for i in range(c.count()):
                c.setItemText(i, tr(c.itemText(i)))
        for t in w.findChildren(QTableWidget):
            for i in range(t.columnCount()):
                it = t.horizontalHeaderItem(i)
                if it:
                    it.setText(tr(it.text()))

    class Translator(QObject):
        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Show:
                if isinstance(obj, QDialog):
                    translate_tree(obj)
                elif isinstance(obj, QMenu):
                    obj.setTitle(tr(obj.title()))
                    for a in obj.actions():
                        a.setText(tr(a.text()))
            return False

    f = Translator(app)
    app.installEventFilter(f)
    app._tg_translator = f
    return f


def ct(combo):
    """currentText() of a combo box, in English."""
    return untr(combo.currentText())


ES.update({
    "Recent files": "Archivos recientes",
    "Open CSV files with millions of rows. Filter, sort, use Excel formulas and pivot tables – on every CPU core, "
    "and your data never leaves this PC.":
        "Abre archivos CSV con millones de filas. Filtra, ordena y usa fórmulas de Excel y tablas dinámicas, con "
        "todos los núcleos del procesador, y tus datos nunca salen de este equipo.",
    "sorted by": "ordenado por", "filter:": "filtro:", "Large-file mode (data on disk)": "Modo archivo grande (datos en disco)",
    "press F9 to recalculate formulas": "pulsa F9 para recalcular las fórmulas", "pending edits": "ediciones pendientes",
    "Spreadsheet for huge CSV files.": "Hoja de cálculo para archivos CSV enormes.",
    "Your data never leaves this computer.": "Tus datos nunca salen de este equipo.",
    "CPU threads available": "Hilos de CPU disponibles", "threads": "hilos", "Engine": "Motor",
    "Data files (*.csv *.tsv *.txt *.parquet *.xlsx *.xlsm *.xls *.ods);;All files (*)":
        "Archivos de datos (*.csv *.tsv *.txt *.parquet *.xlsx *.xlsm *.xls *.ods);;Todos los archivos (*)",
    "CSV (*.csv)": "CSV (*.csv)", "CSV for Excel – semicolon + UTF-8 BOM (*.csv)": "CSV para Excel – punto y coma + BOM UTF-8 (*.csv)",
    "Excel workbook (*.xlsx)": "Libro de Excel (*.xlsx)", "TSV (*.tsv)": "TSV (*.tsv)",
    "Parquet – fast & small (*.parquet)": "Parquet – rápido y pequeño (*.parquet)",
    "Recipe (*.tgrecipe)": "Receta (*.tgrecipe)", "Recipe (*.tgrecipe);;All files (*)": "Receta (*.tgrecipe);;Todos los archivos (*)",
    "Export filtered rows": "Exportar filas filtradas", "Save as": "Guardar como",
    "by": "por", "of": "de",
})


HELP_ES = """\
REFERENCIA DE FÓRMULAS  (se aceptan nombres en inglés y en español: SUM/SUMA, IF/SI, VLOOKUP/BUSCARV…)

Referencias
  [Nombre de columna]  Precio   C   A:A   A2:A100   C15 (una celda)   ; o , entre argumentos

Operadores
  + - * / ^   &(unir texto)   = <> < > <= >=

Agregados  (una columna → un único valor repetido en todas las filas)
  SUMA PROMEDIO MIN MAX CONTAR CONTARA COUNTBLANK MEDIANA STDEV VAR PRODUCT SUMPRODUCT
  Con varios argumentos trabajan sobre la fila:  SUMA([T1];[T2];[T3])
Condicionales
  CONTAR.SI(rango; ">10")  SUMAR.SI(rango; "Madrid"; rango_suma)  PROMEDIO.SI
  CONTAR.SI.CONJUNTO SUMAR.SI.CONJUNTO AVERAGEIFS MAXIFS MINIFS   (criterios como ">=5", "<>x", "ab*")
Lógicas
  SI IFS Y O NO XOR SI.ERROR IFNA ESBLANCO ESNUMERO ISTEXT NA
Matemáticas
  ABS RAIZ EXP LN LOG LOG10 POTENCIA RESIDUO ENTERO TRUNC REDONDEAR ROUNDUP ROUNDDOWN CEILING FLOOR SIGN PI
Texto
  LARGO MAYUSC MINUSC PROPER ESPACIOS IZQUIERDA DERECHA EXTRAE CONCAT CONCATENAR TEXTJOIN SUSTITUIR
  ENCONTRAR HALLAR CONTAINS STARTSWITH ENDSWITH EXACT VALOR TEXTO(x;"0,00" | "dd/mm/yyyy")
Fechas
  HOY AHORA FECHA AÑO MES DIA HOUR MINUTE SECOND WEEKDAY WEEKNUM QUARTER
  DATEVALUE DAYS DATEDIF(inicio;fin;"D"|"M"|"Y") EDATE EOMONTH
Búsqueda
  BUSCARX(valor; [ColClave]; [ColResultado]; si_no_existe)   BUSCARV(valor; A:D; 3)
  Otras hojas abiertas:  BUSCARX([SKU]; Precios![SKU]; Precios![Precio])   BUSCARV([SKU]; 'Lista de precios'!A:C; 3)
  FILA()   ELEGIR   CAMBIAR   JERARQUIA([Ventas]; [Ventas])   SECUENCIA(10)   TEXTOANTES([Email]; "@")   TEXTODESPUES
Listas que llenan las celdas de debajo (matrices dinámicas)
  UNICOS(A:A)   ORDENAR(A2:A100; 1; -1)   FILTRAR(A2:A100; B2:B100>50)   ORDENAR(UNICOS([Ciudad]))
  CONTARA(UNICOS([Ciudad]))  = número de valores distintos

Ejemplos
  =[Precio]*[Uds]
  =SI([Ventas]>1000; "Grande"; "Pequeña")
  =[Ventas]/SUMA([Ventas])
  =REDONDEAR(PROMEDIO([Precio]); 2)
  =IZQUIERDA([CP]; 2) & "-" & MAYUSC([Ciudad])
  =CONTAR.SI([País]; "España")
  =DATEDIF([Alta]; HOY(); "Y")

TRABAJAR COMO EN EXCEL
  • Escribe en cualquier celda; una fórmula empieza por =. Mientras escribes una fórmula, haz clic en
    celdas (o usa las flechas) para insertar referencias; arrastra para un rango. F4 cambia A1 → $A$1 → A$1 → $A1.
  • Los nombres de función se autocompletan; Tab o Intro elige uno y una ayuda muestra los argumentos.
  • Controlador de relleno: arrastra el cuadradito de la esquina de la selección para copiar fórmulas (las
    referencias se mueven con cada fila) o continuar series (1, 2 → 3, 4 · fechas · ene, feb · Item 1, Item 2).
    Doble clic para rellenar hasta la última fila, aunque sean millones.
  • Ctrl+D rellena hacia abajo, Ctrl+R hacia la derecha, Ctrl+Intro escribe en todas las celdas seleccionadas.
  • Copiar y pegar fórmulas ajusta las referencias como en Excel. Pegar ▸ Pegar solo valores.
  • Autosuma (Alt+=) suma los números seleccionados debajo de ellos.
  • Una fórmula rellenada hasta la última fila se convierte en columna con fórmula (ƒ en el encabezado).
  • Las columnas con fórmula (Fórmulas ▸ Nueva columna con fórmula) son la forma rápida: una fórmula para
    todas las filas, calculada con todos los núcleos y recalculada al editar los datos.
  • Desplázate con la rueda, RePág/AvPág, Ctrl+Inicio / Ctrl+Fin, Ctrl+flechas. Ctrl+rueda para el zoom.
    Escribe C1500 o A1:C20 en el cuadro de nombres para ir a una celda o seleccionar un rango.
  • Selecciona una columna entera (clic en su encabezado): la barra de estado muestra Suma/Promedio/Mín/Máx.
  • Ordenar y filtrar nunca copian tus datos; Guardar escribe todas las filas en el orden actual y
    «Exportar filas filtradas» solo lo que muestra el filtro.
  • En modo archivo grande, pulsa F9 para recalcular las fórmulas después de editar.
  • Los archivos Parquet se abren y guardan mucho más rápido que CSV y ocupan mucho menos.
"""

# ---- ribbon, grid and formula bar (version 1.1)
ES.update({
    " – select a cell and press Ctrl+V": " – selecciona una celda y pulsa Ctrl+V",
    "100%": "100 %", "Analysis": "Análisis", "Appearance": "Apariencia", "Apply\nrecipe": "Aplicar\nreceta",
    "AutoFit column width": "Autoajustar ancho de columna", "AutoSum": "Autosuma", "Automation": "Automatización",
    "Calculation": "Cálculo", "Category:": "Categoría:", "Cells": "Celdas", "Clipboard": "Portapapeles",
    "Collapse the ribbon (double-click a tab)": "Contraer la cinta (doble clic en una pestaña)",
    "Columns": "Columnas", "Currency": "Moneda", "Currency  $1,234.50": "Moneda  1.234,50 $",
    "Currency  1,234.50 €": "Moneda  1.234,50 €", "Cut": "Cortar", "Dark mode": "Modo oscuro", "Data": "Datos",
    "Data tools": "Herramientas de datos", "Decimals +": "Decimales +", "Decimals −": "Decimales −",
    "Decrease decimals": "Disminuir decimales", "Increase decimals": "Aumentar decimales",
    "Drag to fill: ": "Arrastra para rellenar: ", "Editing": "Edición", "File": "Archivo",
    "Fill right": "Rellenar hacia la derecha", "Format": "Formato",
    "Formula column: every row uses this formula. Typing in one cell replaces the formula in that cell only.":
        "Columna con fórmula: todas las filas usan esta fórmula. Escribir en una celda reemplaza la fórmula solo en esa celda.",
    "Formula columns": "Columnas con fórmula", "Formulas": "Fórmulas", "Function library": "Biblioteca de funciones",
    "General": "General", "Get data": "Obtener datos", "Help": "Ayuda", "Home": "Inicio", "Insert": "Insertar",
    "Insert\nfunction": "Insertar\nfunción", "Insert function": "Insertar función", "Insert function…": "Insertar función…",
    "Learn": "Aprender",
    "Name box: type a cell (C1500), a row number or a column letter and press Enter":
        "Cuadro de nombres: escribe una celda (C1500), un número de fila o una letra de columna y pulsa Intro",
    "No function matches.": "Ninguna función coincide.", "Number": "Número", "Number  1,234.50": "Número  1.234,50",
    "Number  1,235": "Número  1.235", "Number format": "Formato de número", "Options": "Opciones",
    "Paste values only": "Pegar solo valores", "Percent": "Porcentaje", "Percent  12.5%": "Porcentaje  12,5 %",
    "RECENT FILES": "ARCHIVOS RECIENTES", "Ready": "Listo", "Enter": "Introducir", "Edit": "Modificar",
    "Point": "Señalar", "Recorded\nsteps": "Pasos\ngrabados", "Sample\ndata": "Datos de\nejemplo",
    "Scientific  1.23E+04": "Científico  1,23E+04",
    "Search for a function (e.g. average, date, lookup)…": "Busca una función (p. ej. promedio, fecha, buscar)…",
    "Select all": "Seleccionar todo", "Sheets": "Hojas", "Sort & Filter": "Ordenar y filtrar", "Support": "Soporte",
    "View": "Vista", "Zoom": "Zoom", "Zoom in": "Acercar", "Zoom out": "Alejar", "cells": "celdas",
    "Copied": "Copiadas", "Cancel (Esc)": "Cancelar (Esc)", "Enter (Enter)": "Introducir (Intro)",
    "Insert function (Shift+F3)": "Insertar función (Mayús+F3)", "New blank sheet": "Hoja en blanco nueva",
    "Clear contents (Delete)": "Borrar contenido (Supr)",
    "AutoSum: adds the selected numbers below them, or starts =SUM( in the cell":
        "Autosuma: suma los números seleccionados debajo de ellos, o empieza =SUMA( en la celda",
    "Filling…": "Rellenando…", "Filling the selection…": "Rellenando la selección…", "Pasting…": "Pegando…",
    "Clearing…": "Borrando…", "Average": "Promedio", "Sum": "Suma", "Go to row": "Ir a la fila",
    "Type a cell like C1500, a range like A1:C20, a row number like 250000, or a column letter like F.":
        "Escribe una celda como C1500, un rango como A1:C20, un número de fila como 250000 o una letra de columna como F.",
    "Huge CSV files, Excel formulas, every CPU core.": "Archivos CSV enormes, fórmulas de Excel, todos los núcleos.",
})
PATTERNS += [
    (r"Filling ([\d,]+) cells…", r"Rellenando \1 celdas…"),
    (r"Delete ALL ([\d,]+) rows of this view\?", r"¿Eliminar TODAS las \1 filas de esta vista?"),
    (r"The selection has ([\d,]+) cells – too many for the clipboard \(maximum 2,000,000\)\.\n(.*)",
     r"La selección tiene \1 celdas: demasiadas para el portapapeles (máximo 2.000.000).\nUsa Archivo ▸ Guardar como o "
     r"Exportar filas filtradas para copiar muchos datos."),
    (r"A filled formula in column (.*) refers to other rows of the same column(.*)",
     r"Una fórmula rellenada en la columna \1 usa otras filas de la misma columna (como =D1+1 en D2). "
     r"Usa ROW() para numerar."),
]

ES.update({
    "Ctrl+click / Ctrl+drag": "Ctrl+clic / Ctrl+arrastrar", "Select several separate cells or ranges": "Seleccionar varias celdas o rangos separados",
    "Bold / italic / underline": "Negrita / cursiva / subrayado",
    "Font": "Fuente", "Bold": "Negrita", "Italic": "Cursiva", "Underline": "Subrayado", "Text colour": "Color de texto",
    "Fill colour": "Color de relleno", "Clear format": "Borrar formato", "Clear formatting": "Quitar formato",
    "Align left": "Alinear a la izquierda", "Center": "Centrar", "Align right": "Alinear a la derecha",
    "Left": "Izquierda", "Right": "Derecha", "No colour": "Sin color", "More colours…": "Más colores…", "Colour": "Color",
    "Validation": "Validación", "Data validation…": "Validación de datos…", "Data validation": "Validación de datos",
    "Data validation removed.": "Validación de datos quitada.", "Data validation set for ": "Validación de datos aplicada a ",
    "Updating formulas…": "Actualizando fórmulas…", "Rename sheet…": "Cambiar nombre de hoja…", "Rename sheet": "Cambiar nombre de hoja",
    "Sheet name:": "Nombre de la hoja:",
    "This command can't be used on several separate selections.": "Este comando no se puede usar con varias selecciones separadas.",
    "Use first row as column names": "Usar la primera fila como nombres de columna",
    "Allow:": "Permitir:", "One item per line (or separated by commas)": "Un elemento por línea (o separados por comas)",
    "List items:": "Elementos de la lista:", "Use the distinct values of the first column": "Usar los valores distintos de la primera columna",
    "Minimum:": "Mínimo:", "Maximum / length:": "Máximo / longitud:", "Columns: ": "Columnas: ",
    "Type at least one list item.": "Escribe al menos un elemento de la lista.",
    "Minimum and maximum must be numbers.": "El mínimo y el máximo deben ser números.",
    "Type the maximum length.": "Escribe la longitud máxima.",
    "List": "Lista", "whole number": "número entero", "decimal": "decimal", "number": "número", "Whole number": "Número entero", "Decimal": "Decimal", "Text length": "Longitud del texto",
    "Filter by a list of values…": "Filtrar por una lista de valores…", "Filter by a list of values": "Filtrar por una lista de valores",
    "Paste here (Ctrl+V)": "Pega aquí (Ctrl+V)", "different values": "valores distintos",
    "(one per line). Case and spaces at the ends are ignored.": "(uno por línea). Se ignoran mayúsculas y espacios en los extremos.",
    "Paste the values to keep in": "Pega los valores que quieres conservar en",
    "Searching…": "Buscando…",
    "Tip: type [ or the first letters of a column name to see the column suggestions; Enter or Tab picks one. Also works for functions and other open sheets.":
        "Consejo: escribe [ o las primeras letras de una columna para ver sugerencias; Intro o Tab elige una. También funciona con funciones y otras hojas abiertas.",
})
PATTERNS += [
    (r"Showing the first ([\d,]+) values\. Type in Search to find others\.", r"Se muestran los primeros \1 valores. Escribe en Buscar para encontrar otros."),
    (r"([\d,]+) matching values\. OK shows only the ticked ones\.", r"\1 valores coinciden. Aceptar muestra solo los marcados."),
    (r"List \(([\d,]+) values\)", r"Lista (\1 valores)"),
    (r"Too many cells \(([\d,]+)\) for cell formatting\. Select whole columns instead.*", r"Demasiadas celdas (\1) para dar formato. Selecciona columnas completas."),
    (r"'(.*)' is not allowed in column '(.*)'\. It must be (.*)\.", r"'\1' no está permitido en la columna '\2'. Debe ser \3."),
    (r"one of: (.*)", r"uno de: \1"),
    (r"text of at most (\d+) characters", r"texto de como máximo \1 caracteres"),
    (r"(whole number|decimal|number) between (\S+) and (\S+)", r"\1 entre \2 y \3"),
    (r"(whole number|decimal|number) of at least (\S+)", r"\1 de al menos \2"),
    (r"(whole number|decimal|number) of at most (\S+)", r"\1 de como máximo \2"),
    (r"Flash Fill: ([\d,]+) cells filled\.", r"Relleno rápido: \1 celdas rellenadas."),
    (r"This workbook has (\d+) Excel table\(s\): (.*)", r"Este libro tiene \1 tabla(s) de Excel: \2"),
    (r"Opened (.*) \(([\d.]+) GB\) in (\d+) s – (.*)", r"Abierto \1 (\2 GB) en \3 s – \4"),
    (r"Count: ([\d,]+)", r"Recuento: \1"),
]
_COMPILED[:] = [(re.compile(p, re.S), r) for p, r in PATTERNS]
ES.update({"Delete rows": "Eliminar filas", "AutoFit": "Autoajustar", "Insert column": "Insertar columna",
           "Delete column": "Eliminar columna", "Rename": "Cambiar nombre", "Move left": "Mover a la izquierda",
           "Move right": "Mover a la derecha", "Clear": "Borrar", "Edit formula": "Editar fórmula",
           "To values": "A valores", "Filter by value": "Filtrar por valor"})

# ---- AutoFilter and Get Data (version 1.1)
ES.update({
    "(Blanks)": "(Vacías)", "(Select all)": "(Seleccionar todo)", "(no ODBC drivers found)": "(no hay controladores ODBC)",
    "Above average": "Por encima del promedio", "Below average": "Por debajo del promedio",
    "Add a column with the file name": "Añadir una columna con el nombre del archivo",
    "Address of a CSV, Excel, JSON or Parquet file, or of a web page with tables:":
        "Dirección de un archivo CSV, Excel, JSON o Parquet, o de una página web con tablas:",
    "Advanced filter…": "Filtro avanzado…", "And": "Y", "Or": "O", "Based on the data": "Según los datos",
    "Bottom": "Inferiores", "Top": "Superiores", "Items": "Elementos", "Percent": "Por ciento", "Show": "Mostrar",
    "Clear filter from": "Borrar filtro de", "Connect": "Conectar", "Connection string:": "Cadena de conexión:",
    "Could not read the data: ": "No se pudieron leer los datos: ",
    "Could not read the values: ": "No se pudieron leer los valores: ",
    "Custom AutoFilter": "Autofiltro personalizado", "Custom filter…": "Filtro personalizado…",
    "Data type detection:": "Detección de tipos de datos:", "Database:": "Base de datos:",
    "Decimal comma (1.234,56)": "Coma decimal (1.234,56)",
    "Do not detect data types (all text)": "No detectar tipos de datos (todo texto)", "Driver:": "Controlador:",
    "Excel files (*.xlsx *.xlsm *.xls *.xlsb *.ods)": "Archivos de Excel (*.xlsx *.xlsm *.xls *.xlsb *.ods)",
    "Excel files (first sheet)": "Archivos de Excel (primera hoja)", "Files:": "Archivos:",
    "Filter buttons off": "Botones de filtro desactivados", "Filter buttons on": "Botones de filtro activados",
    "Filter buttons on the column headers (like Excel's AutoFilter)":
        "Botones de filtro en los encabezados de columna (como el Autofiltro de Excel)",
    "Filter with a formula, e.g. =AND([City]=\"Madrid\", [Price]>100)":
        "Filtrar con una fórmula, p. ej. =Y([Ciudad]=\"Madrid\"; [Precio]>100)",
    "First row has headers": "La primera fila tiene encabezados",
    "Folder with the files to combine": "Carpeta con los archivos que combinar",
    "From Clipboard": "Desde el portapapeles", "From Database": "Desde base de datos", "From Excel": "Desde Excel",
    "From Excel workbook…": "Desde un libro de Excel…", "From Folder": "Desde carpeta", "From Folder…": "Desde carpeta…",
    "From JSON…": "Desde JSON…", "From Parquet…": "Desde Parquet…",
    "From SQL Server, MySQL, PostgreSQL… (ODBC)": "Desde SQL Server, MySQL, PostgreSQL… (ODBC)",
    "From SQLite database…": "Desde base de datos SQLite…", "From Text/CSV…": "Desde texto/CSV…",
    "From Web": "Desde la web", "From Web…": "Desde la web…", "From database (ODBC)": "Desde base de datos (ODBC)",
    "Get data": "Obtener datos", "Get\ndata": "Obtener\ndatos", "Get & transform data": "Obtener y transformar datos",
    "Import Excel workbook": "Importar libro de Excel", "Import JSON file": "Importar archivo JSON",
    "Import Parquet file": "Importar archivo Parquet", "Import text / CSV file": "Importar archivo de texto / CSV",
    "Include subfolders": "Incluir subcarpetas", "JSON files": "Archivos JSON",
    "JSON files (*.json *.jsonl *.ndjson)": "Archivos JSON (*.json *.jsonl *.ndjson)",
    "Loading values…": "Cargando valores…", "More options:": "Más opciones:",
    "No files of this type in the folder.": "No hay archivos de este tipo en la carpeta.",
    "Or write an SQL query (optional):": "O escribe una consulta SQL (opcional):", "Parquet files": "Archivos Parquet",
    "Parquet files (*.parquet *.pq)": "Archivos Parquet (*.parquet *.pq)",
    "Password for the database:": "Contraseña de la base de datos:", "Password:": "Contraseña:",
    "Preview query": "Vista previa de la consulta", "Queries": "Consultas", "Recent sources": "Orígenes recientes",
    "Refresh": "Actualizar",
    "Load this sheet's source again (file, folder, database or web)":
        "Vuelve a cargar el origen de esta hoja (archivo, carpeta, base de datos o web)",
    "Refreshing loads the source again and replaces your unsaved changes in this sheet. Continue?":
        "Actualizar vuelve a cargar el origen y reemplaza los cambios sin guardar de esta hoja. ¿Continuar?",
    "SQLite database": "Base de datos SQLite",
    "SQLite databases (*.db *.sqlite *.sqlite3 *.db3);;All files (*)":
        "Bases de datos SQLite (*.db *.sqlite *.sqlite3 *.db3);;Todos los archivos (*)",
    "Search": "Búsqueda", "Searching…": "Buscando…", "Server:": "Servidor:", "Show rows where:": "Mostrar las filas en las que:",
    "Sign in with:": "Iniciar sesión con:", "Text / CSV files": "Archivos de texto / CSV",
    "Text files (*.csv *.tsv *.txt *.tab *.dat);;All files (*)":
        "Archivos de texto (*.csv *.tsv *.txt *.tab *.dat);;Todos los archivos (*)",
    "Text/\nCSV": "Texto/\nCSV", "The clipboard is empty.": "El portapapeles está vacío.",
    "The password is used for this connection only and is never saved.":
        "La contraseña solo se usa para esta conexión y nunca se guarda.",
    "Top 10 AutoFilter": "Autofiltro de diez mejores", "Top 10…": "Diez mejores…",
    "Type a date, for example 2024-03-31 or 31/03/2024": "Escribe una fecha, por ejemplo 2024-03-31 o 31/03/2024",
    "Type a number, for example 1500 or 12.5": "Escribe un número, por ejemplo 1500 o 12,5",
    "User name and password": "Usuario y contraseña", "User name:": "Usuario:",
    "Windows (current user)": "Windows (usuario actual)", "rows": "filas",
    "server name or address, e.g. localhost\\SQLEXPRESS or 10.0.0.5,1433":
        "nombre o dirección del servidor, p. ej. localhost\\SQLEXPRESS o 10.0.0.5,1433",
    "…or a complete connection string / DSN=MyDataSource": "…o una cadena de conexión completa / DSN=MiOrigen",
    "Install the ODBC driver of your database (for example “ODBC Driver 18 for SQL Server”, “MySQL ODBC” or “psqlODBC”) and try again.":
        "Instala el controlador ODBC de tu base de datos (por ejemplo «ODBC Driver 18 for SQL Server», «MySQL ODBC» o «psqlODBC») y vuelve a intentarlo.",
    "Clipboard": "Portapapeles", "Query": "Consulta", "Combine && load": "Combinar y cargar", "Load": "Cargar",
    "Combine files from a folder": "Combinar archivos de una carpeta", "Navigator": "Navegador",
    "Sort A to Z": "Ordenar de A a Z", "Sort Z to A": "Ordenar de Z a A",
    "Sort Smallest to Largest": "Ordenar de menor a mayor", "Sort Largest to Smallest": "Ordenar de mayor a menor",
    "Sort Oldest to Newest": "Ordenar de más antiguos a más recientes",
    "Sort Newest to Oldest": "Ordenar de más recientes a más antiguos",
    "Text filters": "Filtros de texto", "Number filters": "Filtros de número", "Date filters": "Filtros de fecha",
    "Equals…": "Es igual a…", "Does not equal…": "No es igual a…", "Begins with…": "Comienza por…",
    "Ends with…": "Termina con…", "Contains…": "Contiene…", "Does not contain…": "No contiene…",
    "Is greater than…": "Mayor que…", "Is greater than or equal to…": "Mayor o igual que…", "Is less than…": "Menor que…",
    "Is less than or equal to…": "Menor o igual que…", "Between…": "Entre…", "Is before…": "Anterior a…",
    "Is after…": "Posterior a…",
    "equals": "es igual a", "does not equal": "no es igual a", "begins with": "comienza por",
    "does not begin with": "no comienza por", "ends with": "termina con", "does not end with": "no termina con",
    "contains": "contiene", "does not contain": "no contiene", "is greater than": "es mayor que",
    "is greater than or equal to": "es mayor o igual que", "is less than": "es menor que",
    "is less than or equal to": "es menor o igual que", "is before": "es anterior a",
    "is on or before": "es igual o anterior a", "is after": "es posterior a", "is on or after": "es igual o posterior a",
    "Today": "Hoy", "Yesterday": "Ayer", "This week": "Esta semana", "This month": "Este mes",
    "Last month": "Mes pasado", "This year": "Este año", "Last year": "Año pasado",
    "Text comparisons ignore upper/lower case.": "Las comparaciones de texto no distinguen mayúsculas y minúsculas.",
    "Use a dot or a comma for decimals.": "Usa punto o coma para los decimales.",
    "Dates like 2024-03-31 or 31/03/2024.": "Fechas como 2024-03-31 o 31/03/2024.",
    "Filtering…": "Filtrando…",
})
PATTERNS += [
    (r"([\d,]+) of ([\d,]+) rows shown", r"\1 de \2 filas mostradas"),
    (r"Refreshed: ([\d,]+) rows", r"Actualizado: \1 filas"),
    (r"Showing the first ([\d,]+) values\. Type in Search to find others\.",
     r"Se muestran los primeros \1 valores. Escribe en Buscar para encontrar otros."),
    (r"([\d,]+) matching values\. OK shows only the ticked ones\.",
     r"\1 valores coinciden. Aceptar muestra solo los marcados."),
    (r"Preview of the first ([\d,]+) rows · (\d+) columns · delimiter: (.*)",
     r"Vista previa de las primeras \1 filas · \2 columnas · delimitador: \3"),
    (r"Preview of the first ([\d,]+) rows · (\d+) columns", r"Vista previa de las primeras \1 filas · \2 columnas"),
    (r"([\d,]+) files · (.*) MB in total\. Preview of the first rows\.",
     r"\1 archivos · \2 MB en total. Vista previa de las primeras filas."),
    (r"Combining ([\d,]+) files…", r"Combinando \1 archivos…"), (r"Downloading (.*)…", r"Descargando \1…"),
    (r"Refreshing (.*)…", r"Actualizando \1…"), (r"Loading (.*)…", r"Cargando \1…"),
]
_COMPILED[:] = [(re.compile(p, re.S), r) for p, r in PATTERNS]
ES.update({"Tip: drag the selected header to move the column.":
               "Consejo: arrastra el encabezado seleccionado para mover la columna.",
           "Moving columns…": "Moviendo columnas…"})
PATTERNS += [(r"#SPILL! (.*): UNIQUE, SORT and FILTER write their results into the cells below\. Clear the cells under row (\d+) in column (.*), or use an empty column\.",
              r"#¡DESBORDAMIENTO! \1: UNICOS, ORDENAR y FILTRAR escriben sus resultados en las celdas de debajo. Borra las celdas bajo la fila \2 de la columna \3 o usa una columna vacía.")]
_COMPILED[:] = [(re.compile(p, re.S), r) for p, r in PATTERNS]
ES.update({"Find &&\nselect": "Buscar y\nseleccionar"})

# ---- version 1.2: project files, conditional formatting, data tools, automation
ES.update({
    "(loading…)": "(cargando…)", "A folder": "Una carpeta", "A saved recipe file:": "Un archivo de receta guardado:",
    "Above average": "Por encima del promedio", "Above average…": "Por encima del promedio…",
    "Below average…": "Por debajo del promedio…", "Also list rows that did not change": "Incluir también las filas sin cambios",
    "Also make a chart": "Crear también un gráfico", "As many as needed": "Las que hagan falta", "Back": "Atrás",
    "Bar colour:": "Color de la barra:", "Between": "Entre", "Between…": "Entre…", "Blank cells": "Celdas vacías",
    "Blank cells…": "Celdas vacías…", "Blanks": "En blanco", "Blue": "Azul", "Blue fill": "Relleno azul", "Bold": "Negrita",
    "Top N items": "N superiores", "Top N items…": "N superiores…", "Top 10 items…": "10 superiores…",
    "Bottom N items": "N inferiores", "Bottom N items…": "N inferiores…", "Bottom 10 items…": "10 inferiores…",
    "Top N %": "N % superior", "Top N %…": "N % superior…", "Top 10 %…": "10 % superior…",
    "Bottom N %": "N % inferior", "Bottom N %…": "N % inferior…", "Bottom 10 %…": "10 % inferior…",
    "CSV (*.csv);;Excel (*.xlsx);;Parquet (*.parquet)": "CSV (*.csv);;Excel (*.xlsx);;Parquet (*.parquet)",
    "Calculating…": "Calculando…", "Cancel the entry": "Cancelar la entrada",
    "Cells that are not blank": "Celdas que no están vacías", "Cells that are not blank…": "Celdas que no están vacías…",
    "Choose a recipe file.": "Elige un archivo de receta.",
    "Choose an input file or folder that exists.": "Elige un archivo o carpeta de entrada que exista.",
    "Clean": "Limpiar", "Clean\ndata": "Limpiar\ndatos", "Clean & fix": "Limpiar y corregir",
    "Clean (spaces and invisible characters)": "Limpiar (espacios y caracteres invisibles)",
    "Clean and check": "Limpia y revisa", "Clear rules from selected columns": "Borrar reglas de las columnas seleccionadas",
    "Clear rules from the whole sheet": "Borrar reglas de toda la hoja", "Clear the selected cells": "Borrar las celdas seleccionadas",
    "Colour scale": "Escala de color", "Colour scale…": "Escala de color…", "Colour scales": "Escalas de color",
    "Colours:": "Colores:", "Column\nprofile": "Perfil de\ncolumna", "Column profile": "Perfil de columna",
    "Column:": "Columna:", "Command": "Comando", "Compare": "Comparar", "Compare two sheets": "Comparar dos hojas",
    "Compare two sheets…": "Comparar dos hojas…", "Comparison": "Comparación", "Comparison: ": "Comparación: ",
    "Changed": "Modificadas", "Added": "Añadidas", "Removed": "Eliminadas", "Same": "Iguales",
    "Conditional\nformatting": "Formato\ncondicional", "Conditional formatting": "Formato condicional",
    "Conditional formatting rules": "Reglas de formato condicional",
    "Confirm and move down / right": "Confirmar y bajar / ir a la derecha", "Create on a new sheet": "Crear en una hoja nueva",
    "Create scheduled task": "Crear tarea programada", "Custom separator:": "Separador personalizado:",
    "DISTRIBUTION": "DISTRIBUCIÓN", "Data bars": "Barras de datos", "Data bars…": "Barras de datos…",
    "Done. The result was saved.": "Hecho. Se ha guardado el resultado.",
    "Double-click the fill handle": "Doble clic en el controlador de relleno", "Drag a selected header": "Arrastrar un encabezado seleccionado",
    "Drag the fill handle": "Arrastrar el controlador de relleno", "Dupli-\ncates": "Dupli-\ncados",
    "Duplicate values": "Valores duplicados", "Duplicate values…": "Valores duplicados…", "Duplicates": "Duplicados",
    "Edit the cell": "Modificar la celda", "Equal to": "Igual a", "Equal to…": "Igual a…", "Every day": "Cada día",
    "Every month on day": "Cada mes el día", "Every week on": "Cada semana el", "Export to PDF": "Exportar a PDF",
    "Export to PDF / Print": "Exportar a PDF / Imprimir", "Export to PDF / Print…": "Exportar a PDF / Imprimir…",
    "FIELDS – drag them into the boxes below, or double-click": "CAMPOS: arrástralos a los cuadros de abajo o haz doble clic",
    "Fill empty cells": "Rellenar celdas vacías", "Fill empty cells from above": "Rellenar celdas vacías con el valor de arriba",
    "Fill empty cells with…": "Rellenar celdas vacías con…", "Fill formulas or a series": "Rellenar fórmulas o una serie",
    "Fill to the last row": "Rellenar hasta la última fila", "Filter and sort": "Filtra y ordena",
    "First / last cell": "Primera / última celda", "Fix": "Corregir", "Fix similar spellings": "Corregir escrituras parecidas",
    "Fix similar spellings…": "Corregir escrituras parecidas…", "Fix spellings": "Corregir escrituras",
    "Format cells where:": "Dar formato a las celdas que:", "Format with:": "Formato:", "Formulas like Excel": "Fórmulas como en Excel",
    "Freeze": "Inmovilizar", "Freeze\ncolumns": "Inmovilizar\ncolumnas", "Freeze\npanes": "Inmovilizar\npaneles", "Freeze top row": "Inmovilizar fila superior", "Unfreeze panes": "Movilizar paneles", "Freeze panes (rows above and columns left of the selected cell)": "Inmovilizar paneles (filas encima y columnas a la izquierda de la celda)", "Frozen: ": "Inmovilizado: ", "Panes unfrozen.": "Paneles movilizados.",
    "Freeze columns up to the selection": "Inmovilizar columnas hasta la selección",
    "Freeze first column": "Inmovilizar la primera columna", "Gigarow project (*.gigarow)": "Proyecto de Gigarow (*.gigarow)",
    "Gigarow project – keeps formulas, formats and all open sheets (*.gigarow)":
        "Proyecto de Gigarow: guarda fórmulas, formatos y todas las hojas abiertas (*.gigarow)",
    "Gigarow projects and data files (*.gigarow *.csv *.tsv *.txt *.parquet *.xlsx *.xlsm *.xls *.ods);;Gigarow project (*.gigarow);;All files (*)":
        "Proyectos de Gigarow y archivos de datos (*.gigarow *.csv *.tsv *.txt *.parquet *.xlsx *.xlsm *.xls *.ods);;Proyecto de Gigarow (*.gigarow);;Todos los archivos (*)",
    "Gigarow runs the recipe by itself – even when it is closed – on new data, and saves the result. Windows Task Scheduler starts it at the time you choose.":
        "Gigarow ejecuta la receta por sí solo, incluso cerrado, sobre datos nuevos y guarda el resultado. El Programador de tareas de Windows lo inicia a la hora que elijas.",
    "Gigarow was not closed normally last time. Restore the unsaved sheets?":
        "Gigarow no se cerró correctamente la última vez. ¿Recuperar las hojas sin guardar?",
    "Grand total row": "Fila de total general", "Greater than": "Mayor que", "Greater than…": "Es mayor que…",
    "Green": "Verde", "Green fill with dark green text": "Relleno verde con texto verde oscuro",
    "Green – White": "Verde – Blanco", "Green – Yellow – Red": "Verde – Amarillo – Rojo", "Group\nby": "Agrupar\npor",
    "Group by": "Agrupar por", "Hide columns": "Ocultar columnas", "Highlight cells rules": "Resaltar reglas de celdas",
    "Highlight duplicate values": "Resaltar valores duplicados",
    "Include technical details (version, Windows, memory – no data from your files)":
        "Incluir datos técnicos (versión, Windows, memoria; ningún dato de tus archivos)",
    "Input file": "Archivo de entrada", "Input file or folder:": "Archivo o carpeta de entrada:", "Input folder": "Carpeta de entrada",
    "Insert ▸ PivotTable, charts, conditional formatting, comparing two files and SQL queries – all on every CPU core.":
        "Insertar ▸ Tabla dinámica, gráficos, formato condicional, comparar dos archivos y consultas SQL, con todos los núcleos.",
    "Jump to the first / last row or column": "Ir a la primera / última fila o columna",
    "Key column(s) that identify a row (e.g. an ID):": "Columna(s) clave que identifican una fila (p. ej. un ID):",
    "Keyboard\nshortcuts": "Atajos de\nteclado", "Keyboard shortcuts": "Atajos de teclado", "Landscape": "Horizontal",
    "Less than": "Menor que", "Less than…": "Es menor que…", "Light red fill": "Relleno rojo claro",
    "Light red fill with dark red text": "Relleno rojo claro con texto rojo oscuro", "MOST FREQUENT VALUES": "VALORES MÁS FRECUENTES",
    "Manage rules…": "Administrar reglas…", "Merge columns": "Combinar columnas", "Merge columns…": "Combinar columnas…",
    "Move / extend the selection": "Mover / ampliar la selección", "Move columns": "Mover columnas",
    "New / second sheet:": "Hoja nueva / segunda:", "New column name:": "Nombre de la nueva columna:",
    "New rule with a formula…": "Nueva regla con una fórmula…", "Next": "Siguiente",
    "No similar spellings found in this column.": "No se encontraron escrituras parecidas en esta columna.",
    "Not equal to": "Distinto de", "Not equal to…": "Distinto de…", "Number of columns:": "Número de columnas:",
    "Old / first sheet:": "Hoja antigua / primera:", "One file": "Un archivo", "One screen up / down": "Una pantalla arriba / abajo",
    "Open CSV, Excel, Parquet or JSON files of any size – drag them onto the window. Data ▸ Get data also combines a whole folder, reads databases and web pages.":
        "Abre archivos CSV, Excel, Parquet o JSON de cualquier tamaño: arrástralos a la ventana. Datos ▸ Obtener datos también combina una carpeta entera y lee bases de datos y páginas web.",
    "Open anything": "Abre lo que sea", "Open result as a new sheet": "Abrir el resultado en una hoja nueva",
    "Orange": "Naranja", "Orientation:": "Orientación:", "PivotTable": "Tabla dinámica", "PivotTable…": "Tabla dinámica…",
    "Portrait": "Vertical", "Print…": "Imprimir…", "Proper Case": "Nombre Propio", "Purple": "Morado",
    "Put the entry in every selected cell": "Escribir en todas las celdas seleccionadas", "Query result": "Resultado de la consulta",
    "Quick\ntour": "Visita\nrápida", "Quick tour": "Visita rápida", "Recipe": "Receta", "Recipe:": "Receta:",
    "Recipes (*.json)": "Recetas (*.json)", "Red": "Rojo", "Red text": "Texto rojo", "Red – Yellow – Green": "Rojo – Amarillo – Verde",
    "Remove empty rows": "Quitar filas vacías", "Repeat it next month": "Repítelo el mes que viene",
    "Restore defaults": "Restablecer", "Result": "Resultado",
    "Right-click a value to choose Sum, Count, Average, Min, Max…": "Clic derecho en un valor para elegir Suma, Recuento, Promedio, Mín, Máx…",
    "Rows (from the top of the current view):": "Filas (desde arriba de la vista actual):", "Run (Ctrl+Enter)": "Ejecutar (Ctrl+Intro)",
    "Run once now": "Ejecutar ahora una vez", "Running…": "Ejecutando…", "SQL query": "Consulta SQL", "SQL query…": "Consulta SQL…",
    "Save PDF…": "Guardar PDF…", "Save project": "Guardar proyecto",
    "Save project (all sheets, formulas, formats)…": "Guardar proyecto (todas las hojas, fórmulas y formatos)…",
    "Save the result as:": "Guardar el resultado como:", "Schedule\nrecipe": "Programar\nreceta",
    "Schedule a recipe": "Programar una receta", "Schedule a recipe…": "Programar una receta…",
    "Scheduled. You can see or delete it in Windows Task Scheduler, folder “Gigarow”.":
        "Programada. Puedes verla o borrarla en el Programador de tareas de Windows, carpeta «Gigarow».",
    "Scroll sideways": "Desplazar en horizontal", "Select the column / row": "Seleccionar la columna / fila",
    "Send\nfeedback": "Enviar\ncomentarios", "Report on GitHub": "Informar en GitHub", "Send feedback": "Enviar comentarios",
    "Send feedback…": "Enviar comentarios…", "Shortcut (click to change)": "Atajo (clic para cambiar)",
    "Show only duplicate rows": "Mostrar solo filas duplicadas",
    "Showing the first rows while the whole file loads…": "Mostrando las primeras filas mientras se carga el archivo…",
    "Split": "Dividir", "Split column": "Dividir columna", "Split column…": "Dividir columna…",
    "Standard SQL: SELECT, WHERE, GROUP BY, ORDER BY, JOIN between sheets, COUNT, SUM, AVG… Queries use all rows (filters of the sheets are ignored).":
        "SQL estándar: SELECT, WHERE, GROUP BY, ORDER BY, JOIN entre hojas, COUNT, SUM, AVG… Las consultas usan todas las filas (se ignoran los filtros de las hojas).",
    "Start": "Empezar", "Still loading the file – editing is possible in a moment.": "Todavía se está cargando el archivo; podrás editar en un momento.",
    "Styles": "Estilos", "Summarise": "Resume", "Tables:": "Tablas:", "Task name:": "Nombre de la tarea:",
    "Text that begins with": "Texto que comienza por", "Text that begins with…": "Texto que comienza por…",
    "Text that contains": "Texto que contiene", "Text that contains…": "Texto que contiene…",
    "Text that ends with": "Texto que termina en", "Text that ends with…": "Texto que termina en…",
    "The run failed: ": "La ejecución falló: ", "The steps recorded on this sheet": "Los pasos grabados en esta hoja",
    "The task could not be created:": "No se pudo crear la tarea:", "This shortcut is used twice:": "Este atajo se usa dos veces:",
    "Tick the groups to fix. Every value of a group becomes the spelling shown in bold (double-click it to type another).":
        "Marca los grupos que corregir. Cada valor del grupo pasa a escribirse como el que aparece en negrita (doble clic para escribir otro).",
    "Toggle $ in a reference": "Poner o quitar $ en una referencia", "Top / bottom rules": "Reglas superiores / inferiores",
    "Trim spaces": "Quitar espacios", "UPPER CASE": "MAYÚSCULAS", "lower case": "minúsculas",
    "Type = in a cell and click other cells to build a formula. Drag the small square at the corner of the selection to fill it down – or double-click it to fill millions of rows at once.":
        "Escribe = en una celda y haz clic en otras celdas para crear una fórmula. Arrastra el cuadradito de la esquina de la selección para rellenar hacia abajo, o haz doble clic para rellenar millones de filas de una vez.",
    "Every column header has a ▾ button: tick values, search, or use Text, Number and Date filters. Drag a selected header to move the column.":
        "Cada encabezado de columna tiene un botón ▾: marca valores, busca o usa filtros de texto, número y fecha. Arrastra un encabezado seleccionado para mover la columna.",
    "Data ▸ Clean fixes spaces, case and blanks, splits and merges columns and fixes similar spellings. View ▸ Column profile shows what is in a column.":
        "Datos ▸ Limpiar arregla espacios, mayúsculas y vacíos, divide y combina columnas y corrige escrituras parecidas. Vista ▸ Perfil de columna muestra qué hay en una columna.",
    "Every step is recorded. Save it as a recipe and run it on next month's file, or schedule it to run by itself (Data ▸ Automation).":
        "Cada paso queda grabado. Guárdalo como receta y aplícalo al archivo del mes que viene, o prográmalo para que se ejecute solo (Datos ▸ Automatización).",
    "Unfreeze columns": "Movilizar columnas", "Unhide columns": "Mostrar columnas", "Unique values": "Valores únicos",
    "Unique values…": "Valores únicos…", "Use a formula (TRUE = format)": "Usar una fórmula (VERDADERO = formato)",
    "Use a formula (TRUE = format)…": "Usar una fórmula (VERDADERO = formato)…",
    "Use one file or a whole folder (all its files combined)?": "¿Usar un archivo o una carpeta entera (todos sus archivos combinados)?",
    "Uses the current sort, filter, number formats and column widths. Columns that do not fit go on extra pages.":
        "Usa el orden, el filtro, los formatos de número y los anchos actuales. Las columnas que no caben van en páginas adicionales.",
    "Value for the empty cells of": "Valor para las celdas vacías de", "Value:": "Valor:", "Welcome to": "Bienvenido a",
    "What happened, what did you expect, or what would you like Gigarow to do?": "¿Qué pasó, qué esperabas o qué te gustaría que hiciera Gigarow?",
    "When several rules format the same cell, the one higher in the list wins.": "Si varias reglas dan formato a la misma celda, gana la que está más arriba.",
    "When:": "Cuándo:", "White – Blue": "Blanco – Azul", "White – Red": "Blanco – Rojo", "Window": "Ventana",
    "Write as": "Escribir como", "Yellow fill with dark yellow text": "Relleno amarillo con texto amarillo oscuro",
    "Your browser opens a new issue on the project's GitHub page with this text. To help with a crash, also attach the newest file from the log folder.":
        "Tu navegador abre una incidencia nueva en la página de GitHub del proyecto con este texto. Si es por un fallo, adjunta también el archivo más reciente de la carpeta de registros.",
    "and": "y", "at": "a las", "into new columns after it.": "en columnas nuevas a su derecha.",
    "see the log file (Help ▸ Open log folder).": "mira el archivo de registro (Ayuda ▸ Abrir carpeta de registros).",
    "{date} in the name is replaced by the date of the run, so earlier results are kept.":
        "{date} en el nombre se cambia por la fecha de la ejecución, así se conservan los resultados anteriores.",
    "Arrows / Shift+arrows": "Flechas / Mayús+flechas", "Ctrl+arrows": "Ctrl+flechas", "Ctrl+Home / Ctrl+End": "Ctrl+Inicio / Ctrl+Fin",
    "PageUp / PageDown": "RePág / AvPág", "Enter / Tab": "Intro / Tab", "Esc": "Esc", "Delete": "Supr",
    "Ctrl+Space / Shift+Space": "Ctrl+Espacio / Mayús+Espacio", "Ctrl+wheel": "Ctrl+rueda", "Shift+wheel": "Mayús+rueda",
    "Monday": "Lunes", "Tuesday": "Martes", "Wednesday": "Miércoles", "Thursday": "Jueves", "Friday": "Viernes",
    "Saturday": "Sábado", "Sunday": "Domingo", "Rows": "Filas", "Distinct values": "Valores distintos",
    "Min": "Mín", "Max": "Máx", "Mean": "Media", "Median": "Mediana", "Std": "Desv. est.", "Sum": "Suma",
    "Shortest": "Más corto", "Longest": "Más largo", "Average length": "Longitud media", "Show": "Mostrar",
    "Separator:": "Separador:", "Comma  ,": "Coma  ,", "Semicolon  ;": "Punto y coma  ;", "Space": "Espacio",
    "Tab": "Tabulador", "Pipe  |": "Barra vertical  |", "Dash  -": "Guion  -", "Slash  /": "Barra  /", "Custom…": "Personalizado…",
    "Columns A to": "Columnas A a", "Fix ": "Corregir ",
})
PATTERNS += [
    (r"Cleaned (\d+) column\(s\)\.", r"Limpiadas \1 columna(s)."),
    (r"Columns A to (\w+) stay visible while you scroll\.", r"Las columnas A a \1 quedan fijas al desplazarte."),
    (r"PDF saved: (\d+) page\(s\)", r"PDF guardado: \1 página(s)"),
    (r"Preview: ([\d,]+) rows · (\d+) columns", r"Vista previa: \1 filas · \2 columnas"),
    (r"Project saved: (\d+) sheet\(s\) in (.*)", r"Proyecto guardado: \1 hoja(s) en \2"),
    (r"([\d,]+) rows · (\d+) columns", r"\1 filas · \2 columnas"),
    (r"([\d,]+) spellings fixed\.", r"\1 escrituras corregidas."),
    (r"([\d,]+) empty rows removed\.", r"\1 filas vacías eliminadas."),
    (r"Split (.*)", r"Dividir \1"),
]
_COMPILED[:] = [(re.compile(p, re.S), r) for p, r in PATTERNS]
