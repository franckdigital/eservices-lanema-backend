"""Modèle de rapport d'essai du Laboratoire des Eaux et Environnement (LEE), repris du formulaire EN 001-PG 019 version 07 fourni par le LANEMA.

Paramètres, unités, méthodes et critères d'acceptation tels qu'imprimés sur le formulaire (critères : Directives de qualité pour l'eau de
boisson, OMS, édition 2017). Relançable sans risque : ajoute seulement les lignes absentes ; tout se modifie ensuite dans l'application."""
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from labo_rapports.services import installer_modele
from laboratoires.models import Laboratoire

ISO_ICP = "ISO 17294-2 v 2024"

# (code, libellé, unité, méthode, critère, accrédité, secondaire, actif) - ordre du rapport type
LIGNES = [
    ("ph", "pH", "Unité pH", "ISO 10523 v2008", "6,5-8,5", True, False, True),
    ("temp_ph", "Température de mesure du pH", "°C", "Sonde intégrée", "Pas de critère", False, True, True),
    ("conductivite_25", "Conductivité à 25°C", "µs/cm", "ISO 7888 v1985", "Pas de critère", True, False, True),
    ("temp_conductivite", "Température de mesure de la conductivité", "°C", "Sonde intégrée", "Pas de critère", False, True, True),
    ("couleur", "Couleur", "mg Pt-co/l", "ISO 7887 v2011", "≤15", True, False, True),
    ("ph_couleur", "pH de mesure de la couleur", "Unité pH", "ISO 10523 v2008", "Pas de critère", False, True, True),
    ("oxygene_dissous", "Oxygène dissous", "mg/l", "ISO 5814 v2012", "Pas de critère", False, False, True),
    ("saturation_oxygene", "Taux de saturation en oxygène", "%", "ISO 5814 v2012", "Pas de critère", False, False, True),
    ("turbidite", "Turbidité", "NTU", "ISO 7027 v1999", "≤5", False, False, True),
    ("ta", "Titre Alcalimétrique", "°f", "ISO 9963-1 v1994", "Pas de critère", True, False, True),
    ("tac", "Titre Alcalimétrique Complet", "°f", "ISO 9963-1 v1994", "Pas de critère", True, False, True),
    ("hydrogenocarbonate", "Hydrogenocarbonate", "mg/l", "ISO 9963-1 v1994", "Pas de critère", True, False, True),
    ("carbonate", "Carbonate", "mg/l", "ISO 9963-1 v1994", "Pas de critère", True, False, True),
    ("co2_dissous", "Dioxyde de carbone dissous", "mg/l", "NF T90-011v2001", "Pas de critère", False, False, True),
    ("residu_sec", "Résidu sec à 180°C", "mg/l", "NF T90-029v2002", "Pas de critère", False, False, True),
    ("phosphore_total", "Phosphore Total", "mg/l", ISO_ICP, "≤1,5", False, False, True),
    ("chlorure", "Chlorure", "mg/l", "ISO 9297 v1989", "≤250", True, False, True),
    ("permanganate", "Indice de permanganate", "mg/l", "ISO 8467 v93", "≤5", True, False, True),
    ("calcium", "Calcium", "mg/l", "ISO 6058 v1984", "Pas de critère", True, False, True),
    ("somme_ca_mg", "Somme Calcium Magnésium", "°f", "ISO 6059 v1984", "Pas de critère", True, False, True),
    ("sulfate", "Sulfate", "mg/l", "NF T90-040v1986", "≤250", False, False, True),
    ("nitrite", "Nitrite", "mg/l", "ISO 6777 v1984", "≤0,2", True, False, True),
    ("silice", "Silice", "mg/l", "NF T90-007v 2001", "Pas de critère", False, False, True),
    ("magnesium", "Magnésium", "mg/l", ISO_ICP, "≤50", False, False, True),
    ("sodium", "Sodium", "mg/l", ISO_ICP, "≤200", False, False, True),
    ("potassium", "Potassium", "mg/l", ISO_ICP, "≤12", False, False, True),
    ("fer_total", "Fer Total dissous", "mg/l", ISO_ICP, "≤0,3", False, False, True),
    ("manganese", "Manganèse", "mg/l", ISO_ICP, "≤0,4", False, False, True),
    ("aluminium", "Aluminium", "mg/l", ISO_ICP, "≤0,2", False, False, True),
    ("arsenic", "Arsenic", "µg/l", ISO_ICP, "≤10", False, False, True),
    ("cadmium", "Cadmium", "µg/l", ISO_ICP, "≤3", False, False, True),
    ("chrome", "Chrome", "µg/l", ISO_ICP, "≤50", False, False, True),
    ("cuivre", "Cuivre", "mg/l", ISO_ICP, "≤2", False, False, True),
    ("mercure", "Mercure", "µg/l", ISO_ICP, "≤1", False, False, True),
    ("plomb", "Plomb", "µg/l", ISO_ICP, "≤50", False, False, True),
    ("zinc", "Zinc", "µg/l", ISO_ICP, "≤100", False, False, True),
    # paramètres du catalogue du formulaire, disponibles à l'ajout dans un relevé
    ("azote_kjeldahl", "Azote de Kjeldahl", "mg/l", "ISO 5663 v1984", "≤1", False, False, False),
    ("nitrate", "Nitrate", "mg/l", "ISO 7890-3 v1988", "≤50", True, False, False),
    ("mes", "Matière en Suspension(°)", "mg/l", "ISO 11923 v1997", "Pas de critère", False, False, False),
    ("ammonium", "Ammonium", "mg/l", "ISO 7150/1 v1984", "≤1,5", False, False, False),
    ("calcium_icp", "Calcium (ICP)", "mg/l", ISO_ICP, "Pas de critère", False, False, False),
    ("cyanure", "Cyanure", "mg/l", "Kit Commercial Merck", "≤0,2", False, False, False),
    ("fluorure", "Fluorure", "mg/l", "Kit Commercial Merck", "≤1,5", False, False, False),
    ("indice_phenol", "Indice de phénol", "µg/l", "Kit Commercial Merck", "≤100", False, False, False),
]

SIGNATAIRES = [
    ("Responsable Technique", "YAO Kouakou Laurent"),
    ("P/le Responsable Technique, le chef Service", "TRAORE Mariame, Epse YAO"),
    ("P/le Responsable Technique, le chef Service", "NGOUAN Aboua Martial"),
]


class Command(BaseCommand):
    help = "Installe le modèle de rapport d'essai du LEE (formulaire EN 001-PG 019 v07). Relançable sans risque."

    def add_arguments(self, parser):
        parser.add_argument("--service", default="LEE", help="Code du service (Laboratoire des Eaux et Environnement : LEE)")

    def handle(self, *args, **o):
        service = Laboratoire.objects.filter(code=o["service"]).first()
        if service is None:
            raise CommandError(f"Service {o['service']} introuvable.")
        lignes = [{"code": c, "libelle": l, "unite": u, "methode": m, "critere": cr, "accredite": acc, "secondaire": sec, "actif": act}
                  for c, l, u, m, cr, acc, sec, act in LIGNES]
        m, n = installer_modele(
            service, lignes, SIGNATAIRES, code_document="EN 001-PG 019", version="07", date_creation=date(2025, 1, 13), date_revision=date(2027, 12, 13),
            titre="Rapport d'essai", reference_criteres="Références des Critères : Directives de qualité pour l'eau de boisson - Edition 2017 (OMS)",
            notes="Correction de la conductivité à l'aide d'un dispositif de compensation de température\n(°) Filtre GF/A Whatman",
            conclusion_generale="Les avis de conformités ne concernent que les échantillons eau en sortie station et sur le réseau")
        self.stdout.write(f"Modèle de rapport {m.code_document} v{m.version} pour {service.nom} : {n} paramètre(s) ajouté(s), {m.lignes.count()} au total.")
