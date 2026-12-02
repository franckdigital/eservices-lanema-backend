"""Analyse des anciens fichiers Excel (.xlsx, .xlsm) et Word (.docx) des techniciens, pour préparer leur numérisation.

Sécurité : les formules sont lues comme du texte et ne sont JAMAIS exécutées ; les liens externes d'un classeur ne sont pas suivis ;
la taille du fichier et celle de son contenu décompressé sont limitées (protection contre les fichiers piégés).
"""
import io
import re
import zipfile

from rest_framework.exceptions import ValidationError

TAILLE_MAX = 10 * 1024 * 1024
TAILLE_DECOMPRESSEE_MAX = 120 * 1024 * 1024
MAX_FORMULES = 300
MAX_LIGNES_BALAYEES = 2000
EXCEL = (".xlsx", ".xlsm")
WORD = (".docx",)
FONCTION = re.compile(r"\b([A-Z][A-Z0-9\.]{1,30})\(")


def type_de(nom):
    n = (nom or "").lower()
    if n.endswith(EXCEL):
        return "EXCEL"
    if n.endswith(WORD):
        return "WORD"
    if n.endswith((".xls", ".doc")):
        raise ValidationError({"fichier": "Ancien format Office (.xls, .doc) : enregistrez le fichier au format .xlsx ou .docx puis recommencez."})
    raise ValidationError({"fichier": "Formats acceptés : Excel (.xlsx, .xlsm) et Word (.docx)."})


def controler(nom, contenu):
    t = type_de(nom)
    if len(contenu) > TAILLE_MAX:
        raise ValidationError({"fichier": f"Fichier trop volumineux (maximum {TAILLE_MAX // (1024 * 1024)} Mo)."})
    if not zipfile.is_zipfile(io.BytesIO(contenu)):
        raise ValidationError({"fichier": "Ce fichier n'est pas un document Office valide."})
    with zipfile.ZipFile(io.BytesIO(contenu)) as z:
        if sum(i.file_size for i in z.infolist()) > TAILLE_DECOMPRESSEE_MAX:
            raise ValidationError({"fichier": "Contenu décompressé trop volumineux."})
        if t == "EXCEL" and "xl/workbook.xml" not in z.namelist():
            raise ValidationError({"fichier": "Ce fichier n'est pas un classeur Excel valide."})
        if t == "WORD" and "word/document.xml" not in z.namelist():
            raise ValidationError({"fichier": "Ce fichier n'est pas un document Word valide."})
    return t


def _libelle_voisin(ws, cellule):
    """Texte qui décrit une cellule calculée : cellule de gauche (même ligne) sinon cellule du dessus."""
    if cellule.column > 1:
        g = ws.cell(row=cellule.row, column=cellule.column - 1).value
        if isinstance(g, str) and g.strip() and not g.startswith("="):
            return g.strip()[:80]
    if cellule.row > 1:
        h = ws.cell(row=cellule.row - 1, column=cellule.column).value
        if isinstance(h, str) and h.strip() and not h.startswith("="):
            return h.strip()[:80]
    return ""


def analyser_excel(contenu):
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(contenu), data_only=False, keep_links=False)
    except Exception:
        raise ValidationError({"fichier": "Classeur illisible (protégé par mot de passe ou endommagé)."})
    feuilles, fonctions, total_formules = [], set(), 0
    for ws in wb.worksheets[:50]:
        formules, nb = [], 0
        for ligne in ws.iter_rows(min_row=1, max_row=min(ws.max_row or 1, MAX_LIGNES_BALAYEES)):
            for c in ligne:
                v = c.value
                if isinstance(v, str) and v.startswith("="):
                    nb += 1
                    fonctions.update(FONCTION.findall(v.upper()))
                    if len(formules) < MAX_FORMULES:
                        formules.append({"cellule": c.coordinate, "formule": v[:300], "libelle": _libelle_voisin(ws, c)})
        total_formules += nb
        feuilles.append({"nom": ws.title, "lignes": ws.max_row or 0, "colonnes": ws.max_column or 0, "nb_formules": nb, "formules": formules, "visible": ws.sheet_state == "visible"})
    return {"type": "EXCEL", "nb_feuilles": len(feuilles), "nb_formules": total_formules, "fonctions": sorted(fonctions), "feuilles": feuilles,
            "noms_definis": sorted(list(wb.defined_names.keys()))[:50],
            "a_relire": [f"{f['nom']}!{x['cellule']}" for f in feuilles for x in f["formules"]][:20]}


def _texte(xml):
    return re.sub(r"\s+", " ", "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", xml))).strip()


def analyser_word(contenu):
    with zipfile.ZipFile(io.BytesIO(contenu)) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    tableaux = re.findall(r"<w:tbl>.*?</w:tbl>", xml, flags=re.S)
    hors_tableaux = re.sub(r"<w:tbl>.*?</w:tbl>", "", xml, flags=re.S)
    paragraphes = re.findall(r"<w:p[ >].*?</w:p>", hors_tableaux, flags=re.S)
    textes, titres = [], []
    for p in paragraphes:
        t = _texte(p)
        if not t:
            continue
        textes.append(t)
        if re.search(r'<w:pStyle w:val="(Titre|Heading|Title)', p):
            titres.append(t[:120])
    detail_tab = []
    for t in tableaux[:40]:
        lignes = re.findall(r"<w:tr[ >].*?</w:tr>", t, flags=re.S)
        entete = [_texte(c) for c in re.findall(r"<w:tc>.*?</w:tc>", lignes[0], flags=re.S)] if lignes else []
        detail_tab.append({"lignes": len(lignes), "colonnes": len(entete), "entete": [e[:60] for e in entete][:12]})
    tout = " ".join(textes) + " " + " ".join(_texte(t) for t in tableaux)
    champs = re.findall(r"\{\{[^}]{1,60}\}\}|\[[^\]]{1,40}\]|_{4,}|\.{6,}", tout)
    return {"type": "WORD", "nb_paragraphes": len(textes), "nb_tableaux": len(tableaux), "titres": titres[:30], "apercu": textes[:25], "tableaux": detail_tab,
            "nb_champs_a_remplir": len(champs), "champs_detectes": sorted({c.strip() for c in champs if c.strip(". _")})[:40]}


def analyser(nom, contenu):
    t = controler(nom, contenu)
    return t, (analyser_excel(contenu) if t == "EXCEL" else analyser_word(contenu))
