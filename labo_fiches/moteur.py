"""Moteur de calcul du laboratoire (lot A5).

Langage de formules RESTREINT : la formule est analysée en arbre syntaxique puis interprétée nœud par nœud ;
seuls les nombres, les codes de champs, les opérateurs arithmétiques et de comparaison et les fonctions de la liste
FONCTIONS sont admis. Aucun code Python n'est jamais exécuté (pas d'eval, pas d'attribut, pas d'import).

Les calculs se font en décimal (pas d'erreur d'arrondi binaire) ; ARRONDI suit la règle « demi supérieur »
comme Excel (ROUND). Les formules elles-mêmes, les règles d'arrondi et d'incertitude sont saisies et validées par les
responsables scientifiques : ce module ne contient aucune valeur scientifique.
"""
import ast
import math
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

LONGUEUR_MAX = 500
NOEUDS_MAX = 300
EXPOSANT_MAX = 10
NOMBRE_MAX = Decimal("1e30")


class ErreurFormule(ValueError):
    """Formule invalide (syntaxe, nom inconnu, fonction interdite)."""


class ErreurCalcul(ValueError):
    """Calcul impossible sur les valeurs fournies (valeur manquante, division par zéro...)."""


def _dec(v):
    if isinstance(v, bool):
        return Decimal(int(v))
    if isinstance(v, Decimal):
        return v
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            raise ErreurCalcul("Valeur non finie.")
        return Decimal(str(v))
    if isinstance(v, str):
        s = v.strip().replace(" ", "").replace(" ", "").replace(",", ".")
        if not s:
            raise ErreurCalcul("Valeur manquante.")
        try:
            d = Decimal(s)
        except InvalidOperation:
            raise ErreurCalcul(f"« {v} » n'est pas un nombre.")
        if not d.is_finite():
            raise ErreurCalcul("Valeur non finie.")
        return d
    raise ErreurCalcul("Valeur manquante.")


def nombre(v):
    """Convertit une saisie (nombre, texte avec virgule) en Decimal ; None si vide."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    return _dec(v)


def _liste(args):
    """Aplatit les arguments (valeurs et colonnes de tableau) en liste de décimaux, valeurs vides ignorées."""
    out = []
    for a in args:
        if isinstance(a, list):
            out.extend(_dec(x) for x in a if x is not None and not (isinstance(x, str) and not x.strip()))
        elif a is not None:
            out.append(_dec(a))
    return out


def _non_vide(args, fn):
    v = _liste(args)
    if not v:
        raise ErreurCalcul(f"{fn} : aucune valeur.")
    return v


def _moyenne(*a):
    v = _non_vide(a, "MOYENNE")
    return sum(v) / len(v)


def _ecart_type(*a):
    """Écart-type d'échantillon (n-1), comme STDEV / ECARTYPE d'Excel."""
    v = _non_vide(a, "ECART_TYPE")
    if len(v) < 2:
        raise ErreurCalcul("ECART_TYPE : au moins deux valeurs.")
    m = sum(v) / len(v)
    return (sum((x - m) ** 2 for x in v) / (len(v) - 1)).sqrt()


def _cv(*a):
    m = _moyenne(*a)
    if m == 0:
        raise ErreurCalcul("CV : moyenne nulle.")
    return _ecart_type(*a) / abs(m) * 100


def _arrondi(x, n=0):
    n = int(_dec(n))
    if not -6 <= n <= 12:
        raise ErreurCalcul("ARRONDI : nombre de décimales hors limites.")
    return _dec(x).quantize(Decimal(1).scaleb(-n), rounding=ROUND_HALF_UP)


def _racine(x):
    x = _dec(x)
    if x < 0:
        raise ErreurCalcul("RACINE d'un nombre négatif.")
    return x.sqrt()


def _log10(x):
    x = _dec(x)
    if x <= 0:
        raise ErreurCalcul("LOG10 d'un nombre négatif ou nul.")
    return x.log10()


def _ln(x):
    x = _dec(x)
    if x <= 0:
        raise ErreurCalcul("LN d'un nombre négatif ou nul.")
    return x.ln()


def _exp(x):
    x = _dec(x)
    if x > 200:
        raise ErreurCalcul("EXP : valeur trop grande.")
    return x.exp()


def _si(cond, a, b=Decimal(0)):
    return a if cond else b


def _quadratique(*a):
    """Racine de la somme des carrés (composition d'incertitudes-types indépendantes)."""
    v = _non_vide(a, "QUADRATIQUE")
    return sum(x * x for x in v).sqrt()


def _ecart_relatif(a, b):
    """Écart relatif en % entre deux mesures, rapporté à leur moyenne : |a-b| / ((a+b)/2) x 100."""
    a, b = _dec(a), _dec(b)
    m = (a + b) / 2
    if m == 0:
        raise ErreurCalcul("ECART_RELATIF : moyenne nulle.")
    return abs(a - b) / abs(m) * 100


FONCTIONS = {
    "MOYENNE": (_moyenne, "Moyenne arithmétique des valeurs"),
    "SOMME": (lambda *a: sum(_liste(a), Decimal(0)), "Somme des valeurs"),
    "NB": (lambda *a: Decimal(len(_liste(a))), "Nombre de valeurs renseignées"),
    "MIN": (lambda *a: min(_non_vide(a, "MIN")), "Plus petite valeur"),
    "MAX": (lambda *a: max(_non_vide(a, "MAX")), "Plus grande valeur"),
    "ETENDUE": (lambda *a: max(_non_vide(a, "ETENDUE")) - min(_non_vide(a, "ETENDUE")), "Écart entre la plus grande et la plus petite valeur"),
    "ECART_TYPE": (_ecart_type, "Écart-type d'échantillon (n-1), comme ECARTYPE d'Excel"),
    "CV": (_cv, "Coefficient de variation en % (écart-type / moyenne x 100)"),
    "ECART_RELATIF": (_ecart_relatif, "Écart relatif en % entre deux mesures, rapporté à leur moyenne"),
    "QUADRATIQUE": (_quadratique, "Racine de la somme des carrés (incertitudes-types indépendantes)"),
    "ARRONDI": (_arrondi, "ARRONDI(x ; n) : arrondi à n décimales, demi supérieur comme Excel"),
    "ABS": (lambda x: abs(_dec(x)), "Valeur absolue"),
    "RACINE": (_racine, "Racine carrée"),
    "LOG10": (_log10, "Logarithme décimal"),
    "LN": (_ln, "Logarithme népérien"),
    "EXP": (_exp, "Exponentielle"),
    "SI": (_si, "SI(condition ; valeur si vrai ; valeur si faux)"),
}

# Équivalences Excel (anglais et français) -> langage du LANEMA, pour la traduction des anciens classeurs
EQUIVALENCES_EXCEL = {
    "AVERAGE": "MOYENNE", "MOYENNE": "MOYENNE", "SUM": "SOMME", "SOMME": "SOMME", "COUNT": "NB", "NB": "NB", "MIN": "MIN", "MAX": "MAX",
    "STDEV": "ECART_TYPE", "STDEV.S": "ECART_TYPE", "ECARTYPE": "ECART_TYPE", "ECARTYPE.STANDARD": "ECART_TYPE", "ROUND": "ARRONDI", "ARRONDI": "ARRONDI",
    "ABS": "ABS", "SQRT": "RACINE", "RACINE": "RACINE", "LOG10": "LOG10", "LN": "LN", "EXP": "EXP", "IF": "SI", "SI": "SI",
}

_BINOPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b}
_CMP = {ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b, ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b}
_NOM = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _virgules_hors_fonctions(f):
    """Sans point-virgule, une virgule entre deux chiffres hors de toute parenthèse ne peut pas séparer des arguments :
    c'est une virgule décimale (ex. « ABS(ph_1 - ph_2) > 0,1 »). Dans une fonction, elle reste un séparateur (notation Excel)."""
    sortie, prof = [], 0
    for i, ch in enumerate(f):
        if ch == "(":
            prof += 1
        elif ch == ")":
            prof = max(prof - 1, 0)
        elif ch == "," and prof == 0 and 0 < i < len(f) - 1 and f[i - 1].isdigit() and f[i + 1].isdigit():
            ch = "."
        sortie.append(ch)
    return "".join(sortie)


def _preparer(formule):
    if not isinstance(formule, str) or not formule.strip():
        raise ErreurFormule("Formule vide.")
    f = formule.strip().lstrip("=")
    if len(f) > LONGUEUR_MAX:
        raise ErreurFormule(f"Formule trop longue (maximum {LONGUEUR_MAX} caractères).")
    # notation française : point-virgule entre arguments et virgule décimale (2,5) ; ^ pour la puissance ; <> pour différent.
    # Sans point-virgule, la virgule sépare les arguments (notation anglaise d'Excel).
    if ";" in f:
        f = re.sub(r"(?<=\d),(?=\d)", ".", f)
    else:
        f = _virgules_hors_fonctions(f)
    f = f.replace(";", ",").replace("^", "**").replace("<>", "!=")
    f = re.sub(r"(?<![<>!=])=(?!=)", "==", f)
    f = re.sub(r"\bET\b", " and ", f)
    f = re.sub(r"\bOU\b", " or ", f)
    return f


def analyser(formule):
    """Analyse la formule ; renvoie l'arbre et l'ensemble des références (champs et colonnes « tableau.colonne »). Lève ErreurFormule."""
    try:
        arbre = ast.parse(_preparer(formule), mode="eval")
    except SyntaxError:
        raise ErreurFormule("Syntaxe incorrecte (vérifiez les parenthèses et les séparateurs).")
    noeuds = list(ast.walk(arbre))
    if len(noeuds) > NOEUDS_MAX:
        raise ErreurFormule("Formule trop complexe.")
    refs = set()
    for n in noeuds:
        if isinstance(n, (ast.Expression, ast.Load, ast.operator, ast.unaryop, ast.cmpop, ast.boolop, ast.BoolOp, ast.Compare, ast.UnaryOp)):
            continue
        if isinstance(n, ast.BinOp):
            if not isinstance(n.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
                raise ErreurFormule("Opérateur non autorisé.")
            continue
        if isinstance(n, ast.Constant):
            if isinstance(n.value, bool) or not isinstance(n.value, (int, float)):
                raise ErreurFormule("Seuls les nombres sont admis comme constantes.")
            continue
        if isinstance(n, ast.Call):
            if not isinstance(n.func, ast.Name) or n.func.id.upper() not in FONCTIONS or n.keywords:
                nom = n.func.id if isinstance(n.func, ast.Name) else "?"
                raise ErreurFormule(f"Fonction inconnue : {nom}. Fonctions admises : {', '.join(FONCTIONS)}.")
            continue
        if isinstance(n, ast.Attribute):
            if not isinstance(n.value, ast.Name) or not _NOM.match(n.attr):
                raise ErreurFormule("Référence de colonne invalide (forme attendue : tableau.colonne).")
            refs.add(f"{n.value.id}.{n.attr}")
            continue
        if isinstance(n, ast.Name):
            continue
        raise ErreurFormule("Élément non autorisé dans une formule.")
    for n in noeuds:  # noms simples qui ne sont ni des fonctions ni la partie gauche d'une colonne
        if isinstance(n, ast.Call):
            n.func._fonction = True
        if isinstance(n, ast.Attribute):
            n.value._colonne = True
    for n in noeuds:
        if isinstance(n, ast.Name) and not getattr(n, "_fonction", False) and not getattr(n, "_colonne", False):
            refs.add(n.id)
    return arbre, refs


def references(formule):
    return analyser(formule)[1]


def _eval(n, valeurs):
    if isinstance(n, ast.Expression):
        return _eval(n.body, valeurs)
    if isinstance(n, ast.Constant):
        return _dec(n.value)
    if isinstance(n, ast.Name):
        if n.id not in valeurs:
            raise ErreurFormule(f"Champ inconnu : {n.id}.")
        v = valeurs[n.id]
        if v is None or (isinstance(v, str) and not v.strip()):
            raise ErreurCalcul(f"Valeur manquante : {n.id}.")
        return v if isinstance(v, list) else _dec(v)
    if isinstance(n, ast.Attribute):
        cle = f"{n.value.id}.{n.attr}"
        if cle not in valeurs:
            raise ErreurFormule(f"Colonne inconnue : {cle}.")
        return valeurs[cle]
    if isinstance(n, ast.UnaryOp):
        v = _eval(n.operand, valeurs)
        if isinstance(n.op, ast.Not):
            return not v
        v = _dec(v)
        return -v if isinstance(n.op, ast.USub) else v
    if isinstance(n, ast.BinOp):
        a, b = _dec(_eval(n.left, valeurs)), _dec(_eval(n.right, valeurs))
        if isinstance(n.op, ast.Div):
            if b == 0:
                raise ErreurCalcul("Division par zéro.")
            r = a / b
        elif isinstance(n.op, ast.Pow):
            if abs(b) > EXPOSANT_MAX:
                raise ErreurCalcul(f"Exposant limité à {EXPOSANT_MAX}.")
            if a < 0 and b != b.to_integral_value():
                raise ErreurCalcul("Puissance non entière d'un nombre négatif.")
            if a == 0 and b < 0:
                raise ErreurCalcul("Division par zéro.")
            r = a ** b
        else:
            r = _BINOPS[type(n.op)](a, b)
        if abs(r) > NOMBRE_MAX:
            raise ErreurCalcul("Résultat hors limites.")
        return r
    if isinstance(n, ast.Compare):
        g = _dec(_eval(n.left, valeurs))
        for op, d in zip(n.ops, n.comparators):
            d = _dec(_eval(d, valeurs))
            if not _CMP[type(op)](g, d):
                return False
            g = d
        return True
    if isinstance(n, ast.BoolOp):
        if isinstance(n.op, ast.And):
            return all(_eval(v, valeurs) for v in n.values)
        return any(_eval(v, valeurs) for v in n.values)
    if isinstance(n, ast.Call):
        fn = FONCTIONS[n.func.id.upper()][0]
        if n.func.id.upper() == "SI":  # évaluation paresseuse : seule la branche retenue est calculée
            if not 2 <= len(n.args) <= 3:
                raise ErreurFormule("SI attend 2 ou 3 arguments.")
            cond = _eval(n.args[0], valeurs)
            if cond:
                return _eval(n.args[1], valeurs)
            return _eval(n.args[2], valeurs) if len(n.args) == 3 else Decimal(0)
        try:
            return fn(*[_eval(a, valeurs) for a in n.args])
        except TypeError:
            raise ErreurFormule(f"Nombre d'arguments incorrect pour {n.func.id.upper()}.")
    raise ErreurFormule("Élément non autorisé dans une formule.")


def evaluer(formule, valeurs):
    """Calcule la formule avec `valeurs` ({code: nombre | texte | liste pour une colonne}). Renvoie un Decimal (ou un booléen pour une condition)."""
    arbre, _ = analyser(formule)
    with localcontext() as ctx:
        ctx.prec = 28
        try:
            r = _eval(arbre, valeurs)
        except (InvalidOperation, OverflowError, ZeroDivisionError):
            raise ErreurCalcul("Calcul impossible sur ces valeurs.")
    if isinstance(r, list):
        raise ErreurCalcul("Le résultat est une colonne entière : utilisez une fonction (MOYENNE, SOMME...).")
    return r


def formater(valeur, decimales=None):
    """Représentation texte d'un résultat (point décimal) ; arrondi demi supérieur si `decimales` est donné."""
    if valeur is None:
        return None
    if isinstance(valeur, bool):
        return "VRAI" if valeur else "FAUX"
    d = _dec(valeur)
    if decimales is not None:
        d = d.quantize(Decimal(1).scaleb(-int(decimales)), rounding=ROUND_HALF_UP)
        return format(d, "f")
    d = d.normalize()
    return format(d, "f")


def traduire_excel(formule):
    """Propose une formule équivalente dans le langage du LANEMA à partir d'une formule Excel (lecture seule, à relire).

    Renvoie {"proposition", "cellules" (références à remplacer par des codes de champs), "inconnues" (fonctions sans équivalent)}."""
    f = (formule or "").strip().lstrip("=")
    inconnues = []

    def fonction(m):
        nom = m.group(1).upper()
        if nom in EQUIVALENCES_EXCEL:
            return EQUIVALENCES_EXCEL[nom] + "("
        inconnues.append(nom)
        return m.group(0)

    f = re.sub(r"\$?([A-Za-z][A-Za-z0-9_.]*)\s*\(", fonction, f)
    f = f.replace("$", "").replace(";", " ; ")
    cellules = sorted(set(re.findall(r"(?:'[^']+'!|[A-Za-z0-9_]+!)?[A-Z]{1,3}[0-9]{1,7}(?::[A-Z]{1,3}[0-9]{1,7})?", f)))
    f = re.sub(r"\s+", " ", f).replace("( ", "(").replace(" )", ")").strip()
    return {"proposition": f, "cellules": cellules, "inconnues": sorted(set(inconnues))}


def ordre_calcul(formules):
    """Ordre d'évaluation des champs calculés {code: formule} selon leurs dépendances ; lève ErreurFormule en cas de boucle."""
    deps = {c: {r.split(".")[0] for r in references(f)} & set(formules) for c, f in formules.items()}
    ordre, faits, en_cours = [], set(), set()

    def visiter(c, chemin):
        if c in faits:
            return
        if c in en_cours:
            raise ErreurFormule(f"Boucle de calcul : {' -> '.join(chemin + [c])}.")
        en_cours.add(c)
        for d in sorted(deps[c]):
            visiter(d, chemin + [c])
        en_cours.discard(c)
        faits.add(c)
        ordre.append(c)

    for c in sorted(formules):
        visiter(c, [])
    return ordre
