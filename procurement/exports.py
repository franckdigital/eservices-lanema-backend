"""Export Excel du tableau de suivi des marchés."""
import io
from datetime import date

COLONNES = [
    ("N° marché", "numero"), ("Objet", "objet"), ("Direction", "direction"), ("Procédure", "procedure"), ("Statut", "statut_libelle"), ("Attributaire", "attributaire"),
    ("Estimation", "montant_estime"), ("Montant du contrat", "montant_contrat"), ("Commandé", "commandes"), ("Livré", "livre"), ("Engagé", "engage"), ("Payé", "paye"),
    ("Pénalités", "penalites"), ("Reste à payer", "reste_a_payer"), ("% payé", "taux_paiement"), ("Retard (j)", "retard_jours"),
]
MONTANTS = {"montant_estime", "montant_contrat", "commandes", "livre", "engage", "paye", "penalites", "reste_a_payer"}


def suivi_xlsx(exercice, rows):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Suivi des marchés"
    ws["A1"] = f"Tableau de suivi des marchés - Exercice {exercice.code}"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Édité le {date.today():%d/%m/%Y} - montants en FCFA"
    ws.append([])
    ws.append([c[0] for c in COLONNES])
    for cell in ws[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for r in rows:
        ws.append([float(r[k]) if k in MONTANTS and r.get(k) is not None else r.get(k) for _, k in COLONNES])
    for i, (_, k) in enumerate(COLONNES, 1):
        ws.column_dimensions[chr(64 + i)].width = 42 if k == "objet" else 18
        if k in MONTANTS:
            for row in ws.iter_rows(min_row=5, min_col=i, max_col=i):
                row[0].number_format = "# ##0"
    ws.freeze_panes = "A5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
