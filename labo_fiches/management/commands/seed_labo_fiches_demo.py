"""Données de DÉMONSTRATION des lots A4 et A5 (fiches techniques et calculs). Refuse de s'exécuter si DEBUG=False (sauf --force en recette).

Les fiches, formules et cas de test ci-dessous sont FICTIFS : ils illustrent l'outil et ne remplacent pas les fiches réelles
des techniciens ni les formules validées par les responsables scientifiques."""
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from labo_fiches import services
from labo_fiches.models import GabaritFiche
from labo_reception.models import AnalyseDemandee
from labo_referentiels.models import MethodeAnalyse
from laboratoires.models import Laboratoire

PH = {
    "sections": [
        {"titre": "Conditions opératoires", "champs": [
            {"code": "date_mesure", "libelle": "Date de la mesure", "type": "DATE", "obligatoire": True},
            {"code": "phmetre", "libelle": "pH-mètre utilisé", "type": "EQUIPEMENT", "obligatoire": False},
            {"code": "tampon", "libelle": "Solution tampon (lot)", "type": "REACTIF"},
            {"code": "temperature", "libelle": "Température de l'échantillon", "type": "NOMBRE", "unite": "°C", "decimales": 1, "min": "15", "max": "30", "obligatoire": True,
             "aide": "Plage de démonstration : à remplacer par celle de la méthode"},
        ]},
        {"titre": "Mesures", "champs": [
            {"code": "lectures", "libelle": "Lectures successives", "type": "TABLEAU", "lignes": 3, "obligatoire": True, "colonnes": [{"code": "ph", "libelle": "pH lu", "type": "NOMBRE"}]},
            {"code": "ph_moyen", "libelle": "pH (moyenne des lectures)", "type": "CALCUL", "formule": "MOYENNE(lectures.ph)", "decimales": 1, "parametre": "PH", "unite": "unité pH"},
            {"code": "etendue", "libelle": "Étendue des lectures", "type": "CALCUL", "formule": "ETENDUE(lectures.ph)", "decimales": 2},
            {"code": "photo", "libelle": "Photo de l'affichage", "type": "FICHIER"},
        ]},
        {"titre": "Observations", "champs": [{"code": "aspect", "libelle": "Aspect de l'échantillon", "type": "CHOIX", "choix": ["Limpide", "Trouble", "Coloré"]}]},
    ],
    "controles": [{"condition": "etendue > 0.2", "message": "Lectures dispersées (écart de démonstration 0,2) : refaire une lecture", "bloquant": False}],
}
JEUX_PH = [
    {"libelle": "Exemple du cahier des charges", "entrees": {"lectures": [{"ph": "12.4"}, {"ph": "12.6"}, {"ph": "12.5"}]}, "attendus": {"ph_moyen": "12.5", "etendue": "0.20"}},
    {"libelle": "Arrondi au demi supérieur", "entrees": {"lectures": [{"ph": "7.04"}, {"ph": "7.06"}]}, "attendus": {"ph_moyen": "7.1", "etendue": "0.02"}},
]
HUMIDITE = {
    "sections": [
        {"titre": "Pesées", "champs": [
            {"code": "balance", "libelle": "Balance", "type": "EQUIPEMENT"},
            {"code": "m0", "libelle": "Masse de la capsule vide", "type": "NOMBRE", "unite": "g", "decimales": 4, "obligatoire": True},
            {"code": "m1", "libelle": "Capsule + prise d'essai avant étuvage", "type": "NOMBRE", "unite": "g", "decimales": 4, "obligatoire": True},
            {"code": "m2", "libelle": "Capsule + prise d'essai après étuvage", "type": "NOMBRE", "unite": "g", "decimales": 4, "obligatoire": True},
            {"code": "humidite", "libelle": "Humidité", "type": "CALCUL", "formule": "(m1 - m2) / (m1 - m0) * 100", "decimales": 2, "parametre": "HUMIDITE", "unite": "%",
             "aide": "Formule de démonstration à faire valider par le responsable scientifique"},
        ]},
    ],
    "controles": [{"condition": "m2 > m1", "message": "La masse après étuvage ne peut pas dépasser la masse avant étuvage", "bloquant": True}],
}
COND = {
    "sections": [{"titre": "Mesure de la conductivité", "champs": [
        {"code": "conductimetre", "libelle": "Conductimètre utilisé", "type": "EQUIPEMENT"},
        {"code": "temperature", "libelle": "Température de mesure", "type": "NOMBRE", "unite": "°C", "obligatoire": True},
        {"code": "lecture", "libelle": "Conductivité lue", "type": "NOMBRE", "unite": "µS/cm", "obligatoire": True},
        {"code": "conductivite", "libelle": "Conductivité ramenée à 25 °C", "type": "CALCUL", "formule": "lecture / (1 + 0.02 * (temperature - 25))", "decimales": 0,
         "parametre": "CONDUCTIVITE", "unite": "µS/cm", "aide": "Coefficient de démonstration à remplacer par celui de la méthode"},
    ]}],
    "controles": [],
}
CAHIER = {
    "sections": [{"titre": "Cahier de laboratoire", "champs": [
        {"code": "date", "libelle": "Date", "type": "DATE", "obligatoire": True},
        {"code": "operation", "libelle": "Opération réalisée", "type": "TEXTE", "obligatoire": True},
        {"code": "details", "libelle": "Détails et observations", "type": "TEXTE_LONG"},
        {"code": "piece", "libelle": "Photo ou document", "type": "FICHIER"},
    ]}],
    "controles": [],
}


class Command(BaseCommand):
    help = "Données de démonstration des fiches techniques et des calculs (lots A4 et A5) - jamais en production."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **o):
        if not settings.DEBUG and not o["force"]:
            raise CommandError("Refus : DEBUG=False (production ?).")
        call_command("seed_labo_reception_demo", verbosity=0)
        if GabaritFiche.objects.filter(code="FT-PH-DEMO").exists():
            self._traitements()
            self.stdout.write("Démonstration déjà en place.")
            return
        redac, resp = User.objects.get(username="redacteur.labo.demo"), User.objects.get(username="responsable.labo.demo")
        tech = User.objects.get(username="technicien.labo.demo")
        eau = Laboratoire.objects.filter(code="LEE").first()
        m_ph = MethodeAnalyse.objects.get(code="M-PH-01")
        m_hum = MethodeAnalyse.objects.filter(code="M-HUM-01").first()

        def gabarit(code, titre, categorie, structure, jeux, methode=None, service=None, etape="VALIDEE"):
            g = services.creer_gabarit({"code": code, "titre": titre, "categorie": categorie, "methode": methode.pk if methode else None, "service": service.pk if service else None,
                                        "structure": structure}, redac)
            v = g.versions.get()
            services.modifier_version(v, redac, {"jeux_test": jeux})
            if etape in ("EN_VALIDATION", "VALIDEE"):
                services.soumettre_version(v, redac)
            if etape == "VALIDEE":
                services.valider_version(v, resp)
            return g

        g_ph = gabarit("FT-PH-DEMO", "Détermination du pH des eaux (démonstration)", "PH", PH, JEUX_PH, m_ph, eau)
        gabarit("FT-HUM-DEMO", "Humidité des céréales (démonstration)", "PESEE", HUMIDITE,
                [{"libelle": "Cas fictif", "entrees": {"m0": "20.0000", "m1": "25.0000", "m2": "24.4000"}, "attendus": {"humidite": "12.00"}}], m_hum, None, "EN_VALIDATION")
        gabarit("FT-CAHIER-DEMO", "Cahier de laboratoire (démonstration)", "CAHIER", CAHIER, [])

        # Fiche en cours pour l'analyse de pH démarrée sur l'eau de forage (lot A3)
        a = AnalyseDemandee.objects.filter(methode=m_ph, statut="EN_COURS", echantillon__designation__startswith="Eau de forage").first()
        if a:
            f = services.creer_fiche(tech, g_ph, a)
            services.enregistrer(f, tech, {"date_mesure": str(a.date_debut), "temperature": "22.5", "aspect": "Limpide",
                                           "lectures": [{"ph": "7.12"}, {"ph": "7.48"}, {"ph": "7.20"}]}, "Deuxième lecture à confirmer.")
            self.stdout.write(f"Fiche {f.numero} en cours pour {a.echantillon.code_echantillon} (lectures dispersées : contrôle déclenché).")
        self._traitements()
        self.stdout.write("Démonstration créée : /app/fiches (concepteur et fiches remplies) et bouton « Fiche » dans /app/programmation.")

    def _traitements(self):
        """Fiche de traitement multi-paramètres : ajoute une fiche de conductivité (fictive) et rattache les fiches existantes à leur fiche de traitement."""
        from labo_fiches import traitement as trt
        from labo_fiches.models import FicheSaisie

        redac, resp = User.objects.get(username="redacteur.labo.demo"), User.objects.get(username="responsable.labo.demo")
        tech = User.objects.get(username="technicien.labo.demo")
        if not GabaritFiche.objects.filter(code="FT-COND-DEMO").exists():
            g = services.creer_gabarit({"code": "FT-COND-DEMO", "titre": "Conductivité des eaux (démonstration)", "categorie": "PHYSICOCHIMIE",
                                        "service": Laboratoire.objects.filter(code="LEE").values_list("pk", flat=True).first(), "structure": COND}, redac)
            v = g.versions.get()
            services.modifier_version(v, redac, {"jeux_test": [{"libelle": "Cas fictif", "entrees": {"lecture": "500", "temperature": "25"}, "attendus": {"conductivite": "500"}}]})
            services.soumettre_version(v, redac)
            services.valider_version(v, resp)
        for f in FicheSaisie.objects.filter(traitement__isnull=True, echantillon__isnull=False):
            f.traitement = trt.traitement_pour(f.echantillon, f.technicien or tech, f.analyse.service if f.analyse_id else None)
            f.save(update_fields=["traitement"])
            trt.maj_statut(f.traitement)
            t = f.traitement
            g = GabaritFiche.objects.get(code="FT-COND-DEMO")
            if not t.fiches.filter(version__gabarit=g).exists():
                f2 = trt.ajouter_parametre(t, tech, g)
                services.enregistrer(f2, tech, {"lecture": "612", "temperature": "23.4"})
