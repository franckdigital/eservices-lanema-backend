"""Données de DÉMONSTRATION du rapport en grille du LEE : une FET de 4 échantillons et une grille en cours de saisie,
reprenant les valeurs de l'exemple de rapport fourni par le LANEMA. Refuse de s'exécuter si DEBUG=False (sauf --force en recette)."""
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from labo_rapports import services
from labo_rapports.models import Releve
from laboratoires.models import Laboratoire
from qualite import circuit
from qualite.models import Echantillon

POINTS = [("LYCEE HKB", "N 07°03.052  W 003°57.505"), ("CENTRE SODECI", "N 07°03.322  W 003°58.245"), ("HOPITAL", "N 07°03.466  W 003°58.291"), ("T-P", "N 07°04.051  W 003°57.806")]
VALEURS = {  # par paramètre, une valeur par point (exemple de rapport du LEE)
    "ph": ["7.8", "7.9", "7.8", "7.5"], "temp_ph": ["27.6", "27.0", "27.3", "27.3"], "conductivite_25": ["153.0", "119.0", "118", "180.0"],
    "temp_conductivite": ["27.6", "27.0", "27.3", "27.3"], "turbidite": ["4.43", "4.0", "4.52", "1.73"], "ta": ["<2", "<2", "<2", "<2"], "tac": ["6.96", "6.46", "6.46", "6.96"],
    "chlorure": ["9.20", "7.90", "7.2", "9.20"], "permanganate": ["2.09", "2.22", "2.09", "2.28"], "couleur": ["<2", "5", "3", "<2"], "ph_couleur": ["7.3", "7.2", "7.3", "7.3"],
    "nitrite": ["0.013", "0.013", "0.013", "0.012"], "sulfate": ["5.66", "5.55", "5.71", "5.60"],
}
RAPPORT = ["ph", "temp_ph", "conductivite_25", "temp_conductivite", "turbidite", "ta", "tac", "chlorure", "somme_ca_mg", "permanganate", "couleur", "ph_couleur",
           "fer_total", "manganese", "aluminium", "nitrite", "sulfate"]


class Command(BaseCommand):
    help = "Démonstration du rapport d'essai en grille du LEE - jamais en production."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **o):
        if not settings.DEBUG and not o["force"]:
            raise CommandError("Refus : DEBUG=False (production ?).")
        call_command("seed_labo_circuit_demo", verbosity=0)
        call_command("setup_modele_rapport_lee", verbosity=0)
        with transaction.atomic():
            self._creer()

    def _creer(self):
        from demandes.models import DemandeDevis
        from facturation.models import DemandeAnalyse, Proforma

        if DemandeDevis.objects.filter(numero="DV-DEMO-LEE").exists():
            self.stdout.write("Démonstration déjà en place.")
            return
        client, rec, tech = (User.objects.get(username=u) for u in ("client.circuit.demo", "reception.labo.demo", "technicien.labo.demo"))
        eau = Laboratoire.objects.get(code="LEE")
        devis = DemandeDevis.objects.create(numero="DV-DEMO-LEE", client=client, type_analyse="Contrôle de la qualité de l'eau du réseau")
        pro = Proforma.objects.create(numero="PF-DEMO-LEE", client=client, demande_devis=devis, statut="ACCEPTEE")
        da = DemandeAnalyse.objects.create(numero="DA-DEMO-LEE", client=client, demande_devis=devis, proforma=pro)
        echs = []
        for nom, gps in POINTS:
            echs.append(Echantillon.objects.create(designation=f"Eau du réseau - {nom} (démonstration)", type_echantillon="Eau", date_reception=timezone.localdate(), demande=da,
                                                   lieu_prelevement=gps, prelevement_par="LANEMA"))
        f = circuit.creer_fiche(da, {"echantillons": [{"id": e.pk, "laboratoires": [eau.pk], "parametres": "pH, conductivité, turbidité, chlorure, nitrite, sulfate"} for e in echs]}, rec)
        circuit.transmettre_au_laboratoire(f, rec)
        circuit.receptionner_labo(f, eau.pk, "CONFORME", "", tech)
        r = services.creer_releve(f.suivis_labo.get(), tech)
        for l in r.lignes.exclude(code__in=RAPPORT):
            l.delete()
        services.reordonner(r.lignes.all(), [r.lignes.get(code=c).pk for c in RAPPORT])
        for i, (c, (nom, gps)) in enumerate(zip(r.colonnes.all(), POINTS)):
            services.enregistrer_colonne(r, {"descriptif": nom, "localisation": gps}, c)
            for code, vals in VALEURS.items():
                services.saisir(r, tech, r.lignes.get(code=code), c, vals[i])
        self.stdout.write(f"Démonstration créée : /app/resultats, FET {f.numero} (4 échantillons, grille en cours de saisie, {Releve.objects.filter(pk=r.pk).count()} relevé).")
