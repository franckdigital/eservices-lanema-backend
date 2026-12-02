"""Exports Excel : masse salariale, détail par agent, modèle d'import."""
import io
from datetime import date

from django.http import HttpResponse

from . import services


def _classeur(titre, sous_titre, entete, rows):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = titre[:31]
    ws["A1"] = titre
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"{sous_titre} - édité le {date.today():%d/%m/%Y} - montants en FCFA"
    ws.append([])
    ws.append(entete)
    for cell in ws[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for r in rows:
        ws.append([float(v) if hasattr(v, "quantize") else v for v in r])
    for i in range(len(entete)):
        ws.column_dimensions[chr(65 + i) if i < 26 else "A" + chr(65 + i - 26)].width = 22
    ws.freeze_panes = "A5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def masse_xlsx(d, exercice):
    rows = [[m["libelle"], m["effectif"], m["masse"]] for m in d["mensuel"]]
    rows += [[], ["Par direction", "Crédits de personnel", "Masse salariale"]] + [[x["direction"], x["credit"], x["masse"]] for x in d["par_direction"]]
    rows += [[], ["Par nature", "", "Montant"]] + [[lib, "", d["natures"][k]] for k, lib in services.RubriquePaie.NATURES]
    return _classeur("Masse salariale", f"Exercice {exercice.code}", ["Mois", "Effectif payé", "Masse salariale"], rows)


def agents_xlsx(rows, p):
    natures = [k for k, _ in services.RubriquePaie.NATURES]
    entete = ["Matricule", "Nom", "Direction", "Emploi"] + [l for _, l in services.RubriquePaie.NATURES] + ["Brut", "Coût employeur"]
    return _classeur(f"Paie {p.code} par agent", "Document confidentiel", entete, [[r["matricule"], r["nom"], r["direction"], r["emploi"]] + [r[n] for n in natures] + [r["brut"], r["cout_employeur"]] for r in rows])


def modele_xlsx(rubriques):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Paie"
    ws.append(["matricule", "nom", "direction", "emploi"] + [r.code for r in rubriques])
    ws.append(["MAT-0001", "NOM Prénoms", "Nom exact de la direction", "Emploi"] + [0 for _ in rubriques])
    info = wb.create_sheet("Rubriques")
    info.append(["Code", "Libellé", "Nature"])
    for r in rubriques:
        info.append([r.code, r.libelle, r.get_nature_display()])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def reponse_xlsx(contenu, nom):
    r = HttpResponse(contenu, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    r["Content-Disposition"] = f'attachment; filename="{nom}"'
    return r
