"""Données de DÉMONSTRATION des lots A6 et A7 (moyens d'analyse et contrôle qualité). Refuse de s'exécuter si DEBUG=False (sauf --force en recette).

Équipements, lots, critères, cibles et tolérances ci-dessous sont FICTIFS : ils illustrent l'outil et ne remplacent pas les critères
validés par les responsables scientifiques."""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from labo_fiches import services as fiches
from labo_fiches.models import FicheSaisie
from labo_qualite import controle, moyens
from labo_qualite.models import CritereControle
from labo_reception.models import AnalyseDemandee
from labo_referentiels.models import MethodeAnalyse
from laboratoires.models import Laboratoire
from metrologie.models import Equipement, Etalonnage, MaintenancePreventive, PanneEquipement
from stock.models import Article, Lot, Quarantaine


class Command(BaseCommand):
    help = "Données de démonstration des moyens d'analyse et du contrôle qualité (lots A6 et A7) - jamais en production."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **o):
        if not settings.DEBUG and not o["force"]:
            raise CommandError("Refus : DEBUG=False (production ?).")
        call_command("seed_labo_fiches_demo", verbosity=0)
        if CritereControle.objects.filter(code="CQ-PH-TEMOIN-DEMO").exists():
            self.stdout.write("Démonstration déjà en place.")
            return
        jour = timezone.localdate()
        redac, resp = User.objects.get(username="redacteur.labo.demo"), User.objects.get(username="responsable.labo.demo")
        tech = User.objects.get(username="technicien.labo.demo")
        eau, micro, alim = (Laboratoire.objects.filter(code=c).first() for c in ("LEE", "LMP", "LAI"))

        # Lot A6 : équipements dans des états différents
        def equipement(code, designation, type_, service, prochain, statut="OPERATIONNEL"):
            e, _ = Equipement.objects.get_or_create(code=code, defaults={"designation": designation, "type": type_, "laboratoire": service, "statut": statut, "localisation": "Démonstration",
                                                                         "date_dernier_etalonnage": prochain - timedelta(days=365) if prochain else None, "date_prochain_etalonnage": prochain})
            if prochain:
                Etalonnage.objects.get_or_create(equipement=e, date_etalonnage=prochain - timedelta(days=365), defaults={"date_prochain": prochain, "prestataire": "Prestataire (démonstration)"})
            return e

        phm = equipement("DEMO-PHM-01", "pH-mètre de paillasse (démonstration)", "AUTRE", eau, jour + timedelta(days=120))
        equipement("DEMO-BAL-02", "Balance analytique (démonstration)", "BALANCE", alim, jour - timedelta(days=12))
        etuve = equipement("DEMO-ETU-01", "Étuve (démonstration)", "ETUVE", alim, jour + timedelta(days=60))
        PanneEquipement.objects.get_or_create(equipement=etuve, description="Régulation de température défaillante (démonstration)")
        MaintenancePreventive.objects.get_or_create(equipement=phm, date_prevue=jour - timedelta(days=3))

        # Lots de réactifs et de consommables
        def lot(ref, designation, numero, restant, unite, peremption, seuil=0, critique=False):
            a, _ = Article.objects.get_or_create(reference_interne=ref, defaults={"designation": designation, "unite_mesure": unite, "seuil_alerte": seuil, "est_critique": critique})
            l, cree = Lot.objects.get_or_create(article=a, numero_lot=numero, defaults={"quantite_initiale": restant, "quantite_restante": restant, "unite": unite, "date_peremption": peremption})
            if cree:
                a.quantite_stock += restant
                a.save(update_fields=["quantite_stock"])
            return l

        t7 = lot("DEMO-TAMPON-7", "Solution tampon pH 7 (démonstration)", "T7-2026-01", 500, "mL", jour + timedelta(days=200), seuil=100, critique=True)
        lot("DEMO-TAMPON-4", "Solution tampon pH 4 (démonstration)", "T4-2025-09", 250, "mL", jour + timedelta(days=12), seuil=50)
        lot("DEMO-GELOSE", "Gélose lactosée (démonstration)", "GL-2025-03", 20, "boîtes", jour - timedelta(days=5))
        suspect = lot("DEMO-KCL", "Solution KCl 3 M (démonstration)", "KCL-2026-02", 100, "mL", jour + timedelta(days=300))
        Quarantaine.objects.get_or_create(lot=suspect, defaults={"motif": "Flacon reçu ouvert (démonstration)", "mis_en_quarantaine_par": resp})
        moyens.alerter_peremptions()

        # Moyens renseignés sur la fiche de pH en cours (lot A4)
        f = FicheSaisie.objects.filter(version__gabarit__code="FT-PH-DEMO", statut="EN_COURS").first()
        if f:
            fiches.enregistrer(f, tech, {"phmetre": phm.pk, "tampon": {"lot": t7.pk, "quantite": "25"}})

        # Lot A7 : critères (fictifs) saisis par le rédacteur, validés par le responsable
        m_ph, m_micro = MethodeAnalyse.objects.get(code="M-PH-01"), MethodeAnalyse.objects.get(code="M-MICRO-01")

        def critere(**d):
            c = controle.creer_critere(redac, d)
            controle.valider_critere(c, resp)
            return c

        temoin = critere(code="CQ-PH-TEMOIN-DEMO", libelle="Témoin tampon pH 7 (démonstration)", methode=m_ph.pk, type_controle="TEMOIN", service=eau.pk if eau else None, unite="unité pH",
                         valeur_cible="7.00", tolerance="0.10", regle_tendance=4, obligatoire_par_serie=True, frequence="À chaque série (démonstration)")
        rep = critere(code="CQ-PH-REP-DEMO", libelle="Répétabilité du pH (démonstration)", methode=m_ph.pk, type_controle="REPETABILITE", unite="unité pH", tolerance="0.10", nb_mesures_min=2)
        blanc = critere(code="CQ-MICRO-BLANC-DEMO", libelle="Blanc milieu de culture (démonstration)", methode=m_micro.pk, type_controle="BLANC", service=micro.pk if micro else None,
                        unite="UFC", valeur_max="0", frequence="Par lot de milieu (démonstration)")
        critere(code="CQ-PH-EIL-DEMO", libelle="Essai inter-laboratoires pH (démonstration)", methode=m_ph.pk, type_controle="EIL", valeur_cible="7.20", tolerance="0.15", z_max="2")
        controle.creer_critere(redac, {"code": "CQ-HUM-TEMOIN-DEMO", "libelle": "Témoin farine (démonstration, à valider)", "methode": MethodeAnalyse.objects.get(code="M-HUM-01").pk,
                                       "type_controle": "CONTROLE_INTERNE", "valeur_cible": "12.0", "tolerance": "0.5", "unite": "%"})

        # Historique de contrôles : trois jours au-dessus de la cible puis le contrôle du jour (tendance détectée)
        for i, v in enumerate(("7.04", "7.06", "7.03")):
            controle.enregistrer_controle(tech, temoin, {"valeurs": [v], "date_controle": jour - timedelta(days=3 - i), "equipement": phm.pk})
        analyse_ph = AnalyseDemandee.objects.filter(methode=m_ph, statut="EN_COURS").first()
        controle.enregistrer_controle(tech, temoin, {"valeurs": ["7.05", "7.07"], "equipement": phm.pk, "analyses": [analyse_ph.pk] if analyse_ph else []})
        controle.enregistrer_controle(tech, rep, {"valeurs": ["7.21", "7.26"], "equipement": phm.pk})

        # Blanc non conforme : non-conformité ouverte automatiquement, causes analysées, une action en cours
        analyse_micro = AnalyseDemandee.objects.filter(methode__isnull=True, service=micro, statut="EN_COURS").first()
        ctl = controle.enregistrer_controle(User.objects.get(username="technicien2.labo.demo"), blanc, {"valeurs": ["3"], "analyses": [analyse_micro.pk] if analyse_micro else [],
                                                                                                      "commentaire": "Colonies sur la boîte témoin (démonstration)"})
        suivi = ctl.non_conformite.suivi_labo
        controle.traiter_nc(suivi, resp, {"analyse_causes": "Contamination probable lors du coulage des boîtes (démonstration).", "gravite": "MAJEURE"})
        controle.ajouter_action(suivi, resp, {"type": "CORRECTIVE", "description": "Refaire le lot de milieu et contrôler la hotte (démonstration)", "responsable": tech.pk})
        self.stdout.write(f"Démonstration créée : /app/moyens et /app/controle-qualite (non-conformité {ctl.non_conformite.numero} en traitement).")
