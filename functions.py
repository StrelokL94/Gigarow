"""Catalogue of worksheet functions for the Insert Function dialog, autocomplete and syntax tips.

Each entry: name, category, syntax, English description, Spanish description, Spanish name (if any).
"""
from __future__ import annotations

CATEGORIES = ["Math", "Statistical", "Logical", "Text", "Date & time", "Lookup", "Information"]
CATEGORIES_ES = {"Math": "Matemáticas", "Statistical": "Estadísticas", "Logical": "Lógicas", "Text": "Texto",
                 "Date & time": "Fecha y hora", "Lookup": "Búsqueda", "Information": "Información",
                 "All": "Todas", "Most used": "Más usadas"}

_F = [
    # name, category, syntax, en, es
    ("SUM", "Math", "SUM(number1, [number2], …)", "Adds numbers, cells or ranges. With one column it adds the whole column; with A2:A10 only those rows.", "Suma números, celdas o rangos."),
    ("AVERAGE", "Statistical", "AVERAGE(number1, [number2], …)", "Average (arithmetic mean) of the values.", "Promedio (media aritmética) de los valores."),
    ("MIN", "Statistical", "MIN(number1, [number2], …)", "Smallest value.", "Valor mínimo."),
    ("MAX", "Statistical", "MAX(number1, [number2], …)", "Largest value.", "Valor máximo."),
    ("COUNT", "Statistical", "COUNT(value1, [value2], …)", "Counts cells that contain numbers.", "Cuenta las celdas que contienen números."),
    ("COUNTA", "Statistical", "COUNTA(value1, [value2], …)", "Counts cells that are not empty.", "Cuenta las celdas que no están vacías."),
    ("COUNTBLANK", "Statistical", "COUNTBLANK(range)", "Counts empty cells.", "Cuenta las celdas vacías."),
    ("MEDIAN", "Statistical", "MEDIAN(number1, [number2], …)", "Middle value.", "Valor de la mediana."),
    ("STDEV", "Statistical", "STDEV(number1, [number2], …)", "Sample standard deviation.", "Desviación estándar de una muestra."),
    ("VAR", "Statistical", "VAR(number1, [number2], …)", "Sample variance.", "Varianza de una muestra."),
    ("PRODUCT", "Math", "PRODUCT(number1, [number2], …)", "Multiplies all the values.", "Multiplica todos los valores."),
    ("SUMPRODUCT", "Math", "SUMPRODUCT(array1, array2)", "Multiplies the arrays row by row and adds the results.", "Multiplica las matrices fila a fila y suma los resultados."),
    ("COUNTIF", "Statistical", "COUNTIF(range, criteria)", "Counts cells that meet a condition, e.g. \">10\" or \"Madrid\".", "Cuenta las celdas que cumplen una condición."),
    ("SUMIF", "Math", "SUMIF(range, criteria, [sum_range])", "Adds the cells that meet a condition.", "Suma las celdas que cumplen una condición."),
    ("AVERAGEIF", "Statistical", "AVERAGEIF(range, criteria, [average_range])", "Average of the cells that meet a condition.", "Promedio de las celdas que cumplen una condición."),
    ("COUNTIFS", "Statistical", "COUNTIFS(range1, criteria1, [range2, criteria2], …)", "Counts rows that meet several conditions.", "Cuenta las filas que cumplen varias condiciones."),
    ("SUMIFS", "Math", "SUMIFS(sum_range, range1, criteria1, …)", "Adds the cells that meet several conditions.", "Suma las celdas que cumplen varias condiciones."),
    ("AVERAGEIFS", "Statistical", "AVERAGEIFS(average_range, range1, criteria1, …)", "Average with several conditions.", "Promedio con varias condiciones."),
    ("MAXIFS", "Statistical", "MAXIFS(max_range, range1, criteria1, …)", "Largest value among the rows that meet the conditions.", "Máximo de las filas que cumplen las condiciones."),
    ("MINIFS", "Statistical", "MINIFS(min_range, range1, criteria1, …)", "Smallest value among the rows that meet the conditions.", "Mínimo de las filas que cumplen las condiciones."),
    ("IF", "Logical", "IF(condition, value_if_true, [value_if_false])", "Returns one value if the condition is TRUE and another if it is FALSE.", "Devuelve un valor si la condición es VERDADERA y otro si es FALSA."),
    ("IFS", "Logical", "IFS(condition1, value1, [condition2, value2], …)", "Returns the value of the first TRUE condition.", "Devuelve el valor de la primera condición VERDADERA."),
    ("AND", "Logical", "AND(logical1, [logical2], …)", "TRUE if all the arguments are TRUE.", "VERDADERO si todos los argumentos son VERDADEROS."),
    ("OR", "Logical", "OR(logical1, [logical2], …)", "TRUE if any argument is TRUE.", "VERDADERO si algún argumento es VERDADERO."),
    ("NOT", "Logical", "NOT(logical)", "Reverses TRUE and FALSE.", "Invierte VERDADERO y FALSO."),
    ("XOR", "Logical", "XOR(logical1, logical2, …)", "TRUE if an odd number of arguments are TRUE.", "VERDADERO si un número impar de argumentos es VERDADERO."),
    ("IFERROR", "Logical", "IFERROR(value, value_if_error)", "Returns value_if_error when the value is an error.", "Devuelve otro valor si hay un error."),
    ("IFNA", "Logical", "IFNA(value, value_if_na)", "Returns value_if_na when the value is #N/A.", "Devuelve otro valor si el resultado es #N/A."),
    ("ISBLANK", "Information", "ISBLANK(value)", "TRUE if the cell is empty.", "VERDADERO si la celda está vacía."),
    ("ISNUMBER", "Information", "ISNUMBER(value)", "TRUE if the value is a number.", "VERDADERO si el valor es un número."),
    ("ISTEXT", "Information", "ISTEXT(value)", "TRUE if the value is text.", "VERDADERO si el valor es texto."),
    ("NA", "Information", "NA()", "Returns the #N/A value.", "Devuelve el valor #N/A."),
    ("ROW", "Information", "ROW()", "Row number of the cell.", "Número de fila de la celda."),
    ("ABS", "Math", "ABS(number)", "Absolute value.", "Valor absoluto."),
    ("SQRT", "Math", "SQRT(number)", "Square root.", "Raíz cuadrada."),
    ("EXP", "Math", "EXP(number)", "e raised to a power.", "e elevado a una potencia."),
    ("LN", "Math", "LN(number)", "Natural logarithm.", "Logaritmo natural."),
    ("LOG", "Math", "LOG(number, [base])", "Logarithm in the given base (10 by default).", "Logaritmo en la base indicada (10 por defecto)."),
    ("LOG10", "Math", "LOG10(number)", "Base-10 logarithm.", "Logaritmo en base 10."),
    ("POWER", "Math", "POWER(number, power)", "Number raised to a power.", "Número elevado a una potencia."),
    ("MOD", "Math", "MOD(number, divisor)", "Remainder of a division.", "Resto de una división."),
    ("INT", "Math", "INT(number)", "Rounds down to the nearest integer.", "Redondea hacia abajo al entero."),
    ("TRUNC", "Math", "TRUNC(number, [digits])", "Cuts off the decimals.", "Quita los decimales."),
    ("ROUND", "Math", "ROUND(number, digits)", "Rounds to a number of digits.", "Redondea a un número de decimales."),
    ("ROUNDUP", "Math", "ROUNDUP(number, digits)", "Rounds away from zero.", "Redondea alejándose de cero."),
    ("ROUNDDOWN", "Math", "ROUNDDOWN(number, digits)", "Rounds towards zero.", "Redondea hacia cero."),
    ("CEILING", "Math", "CEILING(number, [significance])", "Rounds up to a multiple.", "Redondea hacia arriba a un múltiplo."),
    ("FLOOR", "Math", "FLOOR(number, [significance])", "Rounds down to a multiple.", "Redondea hacia abajo a un múltiplo."),
    ("SIGN", "Math", "SIGN(number)", "1, 0 or -1 depending on the sign.", "1, 0 o -1 según el signo."),
    ("PI", "Math", "PI()", "The number π.", "El número π."),
    ("LEN", "Text", "LEN(text)", "Number of characters.", "Número de caracteres."),
    ("UPPER", "Text", "UPPER(text)", "Converts to upper case.", "Convierte a mayúsculas."),
    ("LOWER", "Text", "LOWER(text)", "Converts to lower case.", "Convierte a minúsculas."),
    ("PROPER", "Text", "PROPER(text)", "Capitalises each word.", "Pone en mayúscula la primera letra de cada palabra."),
    ("TRIM", "Text", "TRIM(text)", "Removes extra spaces.", "Quita los espacios sobrantes."),
    ("LEFT", "Text", "LEFT(text, [num_chars])", "First characters of a text.", "Primeros caracteres de un texto."),
    ("RIGHT", "Text", "RIGHT(text, [num_chars])", "Last characters of a text.", "Últimos caracteres de un texto."),
    ("MID", "Text", "MID(text, start, num_chars)", "Characters from the middle of a text.", "Caracteres del centro de un texto."),
    ("CONCAT", "Text", "CONCAT(text1, [text2], …)", "Joins several texts.", "Une varios textos."),
    ("CONCATENATE", "Text", "CONCATENATE(text1, [text2], …)", "Joins several texts.", "Une varios textos."),
    ("TEXTJOIN", "Text", "TEXTJOIN(delimiter, ignore_empty, text1, …)", "Joins texts with a separator.", "Une textos con un separador."),
    ("SUBSTITUTE", "Text", "SUBSTITUTE(text, old_text, new_text)", "Replaces text inside a text.", "Sustituye un texto por otro."),
    ("FIND", "Text", "FIND(find_text, within_text)", "Position of a text (case-sensitive).", "Posición de un texto (distingue mayúsculas)."),
    ("SEARCH", "Text", "SEARCH(find_text, within_text)", "Position of a text (not case-sensitive).", "Posición de un texto (sin distinguir mayúsculas)."),
    ("CONTAINS", "Text", "CONTAINS(text, find_text)", "TRUE if the text contains find_text.", "VERDADERO si el texto contiene find_text."),
    ("STARTSWITH", "Text", "STARTSWITH(text, prefix)", "TRUE if the text starts with prefix.", "VERDADERO si el texto empieza por el prefijo."),
    ("ENDSWITH", "Text", "ENDSWITH(text, suffix)", "TRUE if the text ends with suffix.", "VERDADERO si el texto termina en el sufijo."),
    ("EXACT", "Text", "EXACT(text1, text2)", "TRUE if both texts are exactly equal.", "VERDADERO si los textos son exactamente iguales."),
    ("VALUE", "Text", "VALUE(text)", "Converts a text to a number.", "Convierte un texto en número."),
    ("TEXT", "Text", "TEXT(value, format)", "Formats a number or date as text, e.g. \"0.00\" or \"dd/mm/yyyy\".", "Da formato de texto a un número o una fecha."),
    ("TODAY", "Date & time", "TODAY()", "Today's date.", "Fecha de hoy."),
    ("NOW", "Date & time", "NOW()", "Current date and time.", "Fecha y hora actuales."),
    ("DATE", "Date & time", "DATE(year, month, day)", "Builds a date.", "Crea una fecha."),
    ("YEAR", "Date & time", "YEAR(date)", "Year of a date.", "Año de una fecha."),
    ("MONTH", "Date & time", "MONTH(date)", "Month of a date (1-12).", "Mes de una fecha (1-12)."),
    ("DAY", "Date & time", "DAY(date)", "Day of the month.", "Día del mes."),
    ("HOUR", "Date & time", "HOUR(datetime)", "Hour (0-23).", "Hora (0-23)."),
    ("MINUTE", "Date & time", "MINUTE(datetime)", "Minute (0-59).", "Minuto (0-59)."),
    ("SECOND", "Date & time", "SECOND(datetime)", "Second (0-59).", "Segundo (0-59)."),
    ("WEEKDAY", "Date & time", "WEEKDAY(date)", "Day of the week (1 = Sunday … 7 = Saturday).", "Día de la semana (1 = domingo … 7 = sábado)."),
    ("WEEKNUM", "Date & time", "WEEKNUM(date)", "Week number of the year.", "Número de semana del año."),
    ("QUARTER", "Date & time", "QUARTER(date)", "Quarter of the year (1-4).", "Trimestre del año (1-4)."),
    ("DATEVALUE", "Date & time", "DATEVALUE(text)", "Converts a text to a date.", "Convierte un texto en fecha."),
    ("DAYS", "Date & time", "DAYS(end_date, start_date)", "Days between two dates.", "Días entre dos fechas."),
    ("DATEDIF", "Date & time", "DATEDIF(start, end, \"D\"|\"M\"|\"Y\")", "Difference between dates in days, months or years.", "Diferencia entre fechas en días, meses o años."),
    ("EDATE", "Date & time", "EDATE(date, months)", "Date a number of months before or after.", "Fecha unos meses antes o después."),
    ("EOMONTH", "Date & time", "EOMONTH(date, months)", "Last day of the month, months before or after.", "Último día del mes, unos meses antes o después."),
    ("XLOOKUP", "Lookup", "XLOOKUP(lookup_value, lookup_column, return_column, [if_not_found])", "Finds a value in a column and returns the value of another column in that row.", "Busca un valor en una columna y devuelve el de otra columna en esa fila."),
    ("UNIQUE", "Lookup", "UNIQUE(range)", "The distinct values of a range or column, listed down from the formula cell (the cells below must be empty).", "Los valores distintos de un rango o columna, listados hacia abajo desde la celda (las celdas de debajo deben estar vacías)."),
    ("SORT", "Lookup", "SORT(range, [sort_index], [order])", "The values of a range sorted, listed down from the formula cell. order: 1 ascending, -1 descending.", "Los valores de un rango ordenados, listados hacia abajo. orden: 1 ascendente, -1 descendente."),
    ("FILTER", "Lookup", "FILTER(range, condition, [if_empty])", "The values of a range where the condition is TRUE, listed down from the formula cell, e.g. FILTER(A2:A100, B2:B100>50).", "Los valores de un rango que cumplen la condición, listados hacia abajo, p. ej. FILTRAR(A2:A100; B2:B100>50)."),
    ("SEQUENCE", "Math", "SEQUENCE(rows, [columns], [start], [step])", "Numbers 1, 2, 3 … listed down from the formula cell.", "Números 1, 2, 3… listados hacia abajo desde la celda."),
    ("RANK", "Statistical", "RANK(value, column, [order])", "Position of each value in the column: 1 = largest (order 0) or smallest (order 1).", "Posición de cada valor en la columna: 1 = el mayor (orden 0) o el menor (orden 1)."),
    ("TEXTBEFORE", "Text", "TEXTBEFORE(text, delimiter, [instance])", "The text before the delimiter, e.g. the user of an e-mail address.", "El texto antes del delimitador, p. ej. el usuario de un e-mail."),
    ("TEXTAFTER", "Text", "TEXTAFTER(text, delimiter, [instance])", "The text after the delimiter, e.g. the domain of an e-mail address.", "El texto después del delimitador, p. ej. el dominio de un e-mail."),
    ("SWITCH", "Logical", "SWITCH(value, match1, result1, …, [default])", "Compares a value with a list and returns the matching result.", "Compara un valor con una lista y devuelve el resultado que coincide."),
    ("CHOOSE", "Lookup", "CHOOSE(index, value1, value2, …)", "Returns the value in position index.", "Devuelve el valor de la posición indicada."),
    ("MATCH", "Lookup", "MATCH(lookup_value, column, 0)", "Position (1 = first row) of a value in a column, also in another sheet. Exact match.", "Posición de un valor en una columna, también de otra hoja. Coincidencia exacta."),
    ("INDEX", "Lookup", "INDEX(column, row)", "The value at a position of a column; combine with MATCH.", "El valor en una posición de una columna; combínala con COINCIDIR."),
    ("LARGE", "Statistical", "LARGE(range, k)", "The k-th largest value.", "El k-ésimo valor mayor."),
    ("SMALL", "Statistical", "SMALL(range, k)", "The k-th smallest value.", "El k-ésimo valor menor."),
    ("PERCENTILE", "Statistical", "PERCENTILE(range, k)", "The k-th percentile, k between 0 and 1.", "El percentil k, entre 0 y 1."),
    ("QUARTILE", "Statistical", "QUARTILE(range, quart)", "Quartile 0 to 4.", "Cuartil de 0 a 4."),
    ("SUBTOTAL", "Math", "SUBTOTAL(function_num, range)", "Subtotal: 9 = SUM, 1 = AVERAGE, 2 = COUNT, 4 = MAX, 5 = MIN.", "Subtotal: 9 = SUMA, 1 = PROMEDIO, 2 = CONTAR, 4 = MAX, 5 = MIN."),
    ("VLOOKUP", "Lookup", "VLOOKUP(lookup_value, table_range, col_index, [FALSE])", "Looks up a value in the first column of a range and returns a column of that row.", "Busca un valor en la primera columna de un rango y devuelve otra columna."),
]

_ES_NAME = {"SUM": "SUMA", "AVERAGE": "PROMEDIO", "COUNT": "CONTAR", "COUNTA": "CONTARA", "IF": "SI",
            "AND": "Y", "OR": "O", "NOT": "NO", "ROUND": "REDONDEAR", "COUNTIF": "CONTAR.SI",
            "SUMIF": "SUMAR.SI", "AVERAGEIF": "PROMEDIO.SI", "COUNTIFS": "CONTAR.SI.CONJUNTO",
            "SUMIFS": "SUMAR.SI.CONJUNTO", "VLOOKUP": "BUSCARV", "XLOOKUP": "BUSCARX", "IFERROR": "SI.ERROR",
            "CONCATENATE": "CONCATENAR", "LEFT": "IZQUIERDA", "RIGHT": "DERECHA", "MID": "EXTRAE",
            "LEN": "LARGO", "UPPER": "MAYUSC", "LOWER": "MINUSC", "TRIM": "ESPACIOS", "TODAY": "HOY",
            "NOW": "AHORA", "YEAR": "AÑO", "MONTH": "MES", "DAY": "DIA", "SQRT": "RAIZ", "POWER": "POTENCIA",
            "MOD": "RESIDUO", "INT": "ENTERO", "MEDIAN": "MEDIANA", "SUBSTITUTE": "SUSTITUIR",
            "ISBLANK": "ESBLANCO", "ISNUMBER": "ESNUMERO", "VALUE": "VALOR", "TEXT": "TEXTO", "DATE": "FECHA",
            "ROW": "FILA", "SEARCH": "HALLAR", "FIND": "ENCONTRAR", "UNIQUE": "UNICOS", "SORT": "ORDENAR",
            "FILTER": "FILTRAR", "SEQUENCE": "SECUENCIA", "TEXTBEFORE": "TEXTOANTES", "TEXTAFTER": "TEXTODESPUES",
            "SWITCH": "CAMBIAR", "CHOOSE": "ELEGIR", "MATCH": "COINCIDIR", "INDEX": "INDICE", "LARGE": "K.ESIMO.MAYOR", "SMALL": "K.ESIMO.MENOR", "PERCENTILE": "PERCENTIL", "QUARTILE": "CUARTIL", "SUBTOTAL": "SUBTOTALES", "RANK": "JERARQUIA"}

MOST_USED = ["SUM", "AVERAGE", "IF", "COUNT", "COUNTIF", "SUMIF", "XLOOKUP", "VLOOKUP", "UNIQUE", "ROUND", "MAX",
             "MIN", "IFERROR", "CONCAT", "TODAY"]

FUNCTIONS = {}
for _n, _c, _s, _en, _es in _F:
    FUNCTIONS[_n] = {"name": _n, "category": _c, "syntax": _s, "en": _en, "es": _es, "es_name": _ES_NAME.get(_n)}

# every name the parser accepts (English + Spanish) -> canonical entry
_LOOKUP = {}
for _n, _e in FUNCTIONS.items():
    _LOOKUP[_n] = _e
    if _e["es_name"]:
        _LOOKUP[_e["es_name"]] = _e


def lang():
    from i18n import LANG
    return LANG


def describe(name: str) -> dict | None:
    return _LOOKUP.get(name.upper())


def display_name(entry) -> str:
    """Name shown to the user: the Spanish Excel name in the Spanish interface when there is one."""
    if lang() == "es" and entry["es_name"]:
        return entry["es_name"]
    return entry["name"]


def syntax(entry) -> str:
    s = entry["syntax"]
    if lang() == "es":
        if entry["es_name"]:
            s = entry["es_name"] + s[len(entry["name"]):]
        s = s.replace(", ", "; ")
    return s


def description(entry) -> str:
    return entry["es"] if lang() == "es" else entry["en"]


def category_label(cat: str) -> str:
    return CATEGORIES_ES.get(cat, cat) if lang() == "es" else cat


def completion_names() -> list[str]:
    """Names offered by autocomplete, in the interface language first."""
    names = sorted({display_name(e) for e in FUNCTIONS.values()})
    if lang() == "es":
        names += sorted(n for n in FUNCTIONS if n not in names)
    return names
