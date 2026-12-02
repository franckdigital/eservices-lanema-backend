"""Catalogue de départ du lot A1, tiré de la capacité analytique des laboratoires de la DEA (document « DEA »).

Relançable et non destructif : ne modifie jamais ce qui existe déjà. Ne contient AUCUNE norme, méthode, limite ni seuil : ces valeurs sont saisies par les laboratoires
puis validées par leurs responsables. Les paramètres, unités et matrices ci-dessous sont une liste de départ à confirmer par les laboratoires.
"""
from django.core.management.base import BaseCommand

from labo_referentiels.models import DomaineAnalyse, Matrice, ParametreAnalytique, UniteMesure

DOMAINES = [("CHIM", "Analyses chimiques", 1), ("PHYS", "Analyses physiques", 2), ("MICRO", "Analyses microbiologiques", 3), ("ORGA", "Analyses organoleptiques", 4)]

# symbole, libellé, grandeur
UNITES = [("unité pH", "Unité pH", "acidité"), ("%", "Pourcentage", "fraction massique"), ("g/100 g", "Grammes pour 100 grammes", "fraction massique"), ("mg/L", "Milligrammes par litre", "concentration massique"),
          ("µg/L", "Microgrammes par litre", "concentration massique"), ("mg/kg", "Milligrammes par kilogramme", "teneur massique"), ("µg/kg", "Microgrammes par kilogramme", "teneur massique"),
          ("µS/cm", "Microsiemens par centimètre", "conductivité électrique"), ("NTU", "Unités de turbidité néphélométriques", "turbidité"), ("°C", "Degré Celsius", "température"),
          ("UFC/g", "Unités formant colonies par gramme", "dénombrement"), ("UFC/mL", "Unités formant colonies par millilitre", "dénombrement"),
          ("UFC/100 mL", "Unités formant colonies pour 100 millilitres", "dénombrement"), ("présence/absence", "Présence ou absence", "qualitatif")]

MATRICES = [("EAUX_USEES", "Eaux usées"), ("EAUX_PROCESS", "Eaux de process"), ("EAUX_PROPRES", "Eaux propres"), ("CEREALES", "Céréales et dérivés"), ("ALIMENTS", "Produits alimentaires"),
            ("INDUSTRIELS", "Produits industriels"), ("PETROLIERS", "Produits pétroliers")]

# code, libellé, domaine, unité par défaut (si non ambiguë), type de résultat
PARAMETRES = [
    ("PH", "pH", "PHYS", "unité pH", "NUMERIQUE"), ("CONDUCTIVITE", "Conductivité électrique", "PHYS", "µS/cm", "NUMERIQUE"), ("TURBIDITE", "Turbidité", "PHYS", "NTU", "NUMERIQUE"),
    ("TEMPERATURE", "Température", "PHYS", "°C", "NUMERIQUE"),
    ("DCO", "Demande chimique en oxygène (DCO)", "CHIM", "mg/L", "NUMERIQUE"), ("DBO5", "Demande biochimique en oxygène (DBO5)", "CHIM", "mg/L", "NUMERIQUE"),
    ("MEST", "Matières en suspension totales (MEST)", "CHIM", "mg/L", "NUMERIQUE"), ("AZOTE_TOTAL", "Azote total", "CHIM", "mg/L", "NUMERIQUE"), ("PHOSPHORE_TOTAL", "Phosphore total", "CHIM", "mg/L", "NUMERIQUE"),
    ("AZOTE_KJELDAHL", "Azote de Kjeldahl", "CHIM", None, "NUMERIQUE"), ("TITRE_ALCALIMETRIQUE", "Titre alcalimétrique", "CHIM", None, "NUMERIQUE"), ("INDICE_PERMANGANATE", "Indice de permanganate", "CHIM", "mg/L", "NUMERIQUE"),
    ("AMMONIUM", "Ammonium", "CHIM", "mg/L", "NUMERIQUE"), ("SULFATE", "Sulfate", "CHIM", "mg/L", "NUMERIQUE"), ("CHLORURE", "Chlorure", "CHIM", "mg/L", "NUMERIQUE"), ("NITRITE", "Nitrite", "CHIM", "mg/L", "NUMERIQUE"),
    ("NITRATE", "Nitrate", "CHIM", "mg/L", "NUMERIQUE"), ("FLUORURE", "Fluorure", "CHIM", "mg/L", "NUMERIQUE"), ("FER_TOTAL_DISSOUS", "Fer total dissous", "CHIM", "mg/L", "NUMERIQUE"),
    ("MANGANESE", "Manganèse", "CHIM", None, "NUMERIQUE"), ("OXYGENE_DISSOUS", "Oxygène dissous", "CHIM", "mg/L", "NUMERIQUE"), ("CO2_LIBRE", "Dioxyde de carbone libre", "CHIM", "mg/L", "NUMERIQUE"),
    ("COT", "Carbone organique total", "CHIM", "mg/L", "NUMERIQUE"), ("CYANURE", "Cyanure", "CHIM", None, "NUMERIQUE"), ("PESTICIDES", "Pesticides", "CHIM", None, "NUMERIQUE"),
    ("ALUMINIUM", "Aluminium", "CHIM", None, "NUMERIQUE"), ("ARSENIC", "Arsenic", "CHIM", None, "NUMERIQUE"), ("CADMIUM", "Cadmium", "CHIM", None, "NUMERIQUE"), ("CHROME", "Chrome", "CHIM", None, "NUMERIQUE"),
    ("CUIVRE", "Cuivre", "CHIM", None, "NUMERIQUE"), ("MERCURE", "Mercure", "CHIM", None, "NUMERIQUE"), ("PLOMB", "Plomb", "CHIM", None, "NUMERIQUE"), ("ZINC", "Zinc", "CHIM", None, "NUMERIQUE"),
    ("HUMIDITE", "Humidité", "CHIM", "%", "NUMERIQUE"), ("ACIDITE_GRASSE", "Acidité grasse", "CHIM", None, "NUMERIQUE"), ("MATIERES_AZOTEES", "Matières azotées", "CHIM", "%", "NUMERIQUE"),
    ("MATIERES_GRASSES", "Matières grasses", "CHIM", "%", "NUMERIQUE"), ("FINESSE", "Finesse", "PHYS", None, "NUMERIQUE"), ("FIBRES", "Fibres", "CHIM", "%", "NUMERIQUE"),
    ("TENEUR_FER", "Teneur en fer", "CHIM", None, "NUMERIQUE"), ("ACIDE_FOLIQUE", "Teneur en acide folique", "CHIM", None, "NUMERIQUE"), ("AFLATOXINE", "Aflatoxine", "CHIM", None, "NUMERIQUE"),
    ("VITAMINES", "Vitamines", "CHIM", None, "NUMERIQUE"), ("OGM", "OGM", "CHIM", None, "QUALITATIF"),
    ("GERMES_AEROBIES", "Germes aérobies mésophiles", "MICRO", None, "DENOMBREMENT"), ("COLIFORMES_TOTAUX", "Coliformes totaux", "MICRO", None, "DENOMBREMENT"),
    ("COLIFORMES_THERMOTOLERANTS", "Coliformes thermotolérants", "MICRO", None, "DENOMBREMENT"), ("E_COLI", "Escherichia coli", "MICRO", None, "DENOMBREMENT"),
    ("CLOSTRIDIUM_SR", "Clostridium sulfito-réducteurs", "MICRO", None, "DENOMBREMENT"), ("STAPH_PATHOGENES", "Staphylocoques pathogènes", "MICRO", None, "DENOMBREMENT"),
    ("STAPH_AUREUS", "Staphylococcus aureus", "MICRO", None, "DENOMBREMENT"), ("SALMONELLES", "Salmonelles", "MICRO", "présence/absence", "QUALITATIF"),
    ("LEVURES", "Levures", "MICRO", None, "DENOMBREMENT"), ("MOISISSURES", "Moisissures", "MICRO", None, "DENOMBREMENT"),
    ("GOUT", "Goût", "ORGA", None, "QUALITATIF"), ("COULEUR", "Couleur", "ORGA", None, "QUALITATIF"), ("ASPECT", "Aspect", "ORGA", None, "QUALITATIF"), ("ODEUR", "Odeur", "ORGA", None, "QUALITATIF"),
]


def mettre_en_place():
    n = {"domaines": 0, "unites": 0, "matrices": 0, "parametres": 0}
    domaines = {}
    for code, lib, ordre in DOMAINES:
        d, c = DomaineAnalyse.objects.get_or_create(code=code, defaults={"libelle": lib, "ordre": ordre})
        domaines[code], n["domaines"] = d, n["domaines"] + int(c)
    unites = {}
    for sym, lib, grandeur in UNITES:
        u, c = UniteMesure.objects.get_or_create(symbole=sym, defaults={"libelle": lib, "grandeur": grandeur})
        unites[sym], n["unites"] = u, n["unites"] + int(c)
    for code, lib in MATRICES:
        n["matrices"] += int(Matrice.objects.get_or_create(code=code, defaults={"libelle": lib})[1])
    for code, lib, dom, unite, type_res in PARAMETRES:
        c = ParametreAnalytique.objects.get_or_create(code=code, defaults={"libelle": lib, "domaine": domaines[dom], "unite_defaut": unites.get(unite) if unite else None, "type_resultat": type_res})[1]
        n["parametres"] += int(c)
    return n


class Command(BaseCommand):
    help = "Catalogue de départ des référentiels du laboratoire (lot A1), à confirmer par les laboratoires."

    def handle(self, *args, **opts):
        n = mettre_en_place()
        self.stdout.write(f"Référentiels du laboratoire : {n['domaines']} domaine(s), {n['unites']} unité(s), {n['matrices']} matrice(s), {n['parametres']} paramètre(s) ajoutés.")
