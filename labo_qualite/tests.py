from datetime import timedelta
from decimal import Decimal

from django.test import override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from labo_fiches import services as fiches
from labo_fiches.tests import JEUX, STRUCTURE, Base
from labo_reception import services as reception
from metrologie.models import Equipement, MaintenancePreventive, PanneEquipement
from notifications.models import Notification
from qualite.models import ActionQualite
from stock.models import Alerte, Article, Lot, MouvementStock, Quarantaine, SortieStock

from . import controle, moyens
from .models import ControleQualite, CritereControle, SuiviNonConformite, UtilisationMoyen

API = "/api/labo/controle-qualite/"
AUJ = timezone.localdate


def structure_moyens():
    s = {"sections": [dict(sec) for sec in STRUCTURE["sections"]], "controles": STRUCTURE["controles"]}
    s["sections"].append({"titre": "Moyens", "champs": [{"code": "phmetre", "libelle": "pH-mètre", "type": "EQUIPEMENT"}, {"code": "tampon", "libelle": "Tampon", "type": "REACTIF"}]})
    return s


class MoyensBase(Base):
    def setUp(self):
        super().setUp()
        self.eq = Equipement.objects.create(code="PH-01", designation="pH-mètre", date_prochain_etalonnage=AUJ() + timedelta(days=90))
        self.art = Article.objects.create(reference_interne="TAMPON-7", designation="Solution tampon", quantite_stock=100, seuil_alerte=10, unite_mesure="mL")
        self.lot = Lot.objects.create(article=self.art, numero_lot="L1", quantite_initiale=100, quantite_restante=100, unite="mL", date_peremption=AUJ() + timedelta(days=200))

    def fiche(self, valeurs_moyens):
        g = self.gabarit(structure=structure_moyens(), jeux=JEUX, code=f"FT-M-{GabaritCompteur.suivant()}")
        f = fiches.creer_fiche(self.tech, g, self.analyse_en_cours())
        fiches.enregistrer(f, self.tech, {**self.mesures("7.0", "7.2"), **valeurs_moyens})
        return f


class GabaritCompteur:
    n = 0

    @classmethod
    def suivant(cls):
        cls.n += 1
        return cls.n


class EtatMoyensTests(MoyensBase):
    def test_equipement_panne_maintenance_etalonnage(self):
        self.assertEqual(moyens.etat_equipement(self.eq), ([], []))
        PanneEquipement.objects.create(equipement=self.eq, description="Électrode cassée")
        MaintenancePreventive.objects.create(equipement=self.eq, date_prevue=AUJ() - timedelta(days=2))
        bloq, alertes = moyens.etat_equipement(self.eq)
        self.assertIn("panne déclarée", bloq[0])
        self.assertIn("maintenance préventive", alertes[0])
        self.eq.date_prochain_etalonnage = AUJ() - timedelta(days=1)
        self.eq.statut = "MAINTENANCE"
        self.assertEqual(len(moyens.etat_equipement(self.eq)[0]), 3)

    def test_lot_peremption_quarantaine_quantite(self):
        self.assertEqual(moyens.etat_lot(self.lot, quantite=Decimal("150"))[0], ["Solution tampon lot L1 : quantité insuffisante (100 mL restant)"])
        self.lot.date_peremption = AUJ() + timedelta(days=5)
        self.assertIn("périme le", moyens.etat_lot(self.lot)[1][0])
        Quarantaine.objects.create(lot=self.lot, motif="Contamination suspectée")
        self.lot.date_peremption = AUJ() - timedelta(days=1)
        self.assertEqual(len(moyens.etat_lot(self.lot)[0]), 2)


class UtilisationEtStockTests(MoyensBase):
    def test_moyen_non_conforme_bloque_la_soumission(self):
        self.eq.date_prochain_etalonnage = AUJ() - timedelta(days=3)
        self.eq.save()
        f = self.fiche({"phmetre": self.eq.pk})
        with self.assertRaises(ValidationError) as ctx:
            fiches.soumettre(f, self.tech)
        self.assertTrue(any("étalonnage échu" in m for m in ctx.exception.detail["anomalies"]))
        with override_settings(LABO_MOYENS_NON_CONFORMES_BLOQUANTS=False):
            fiches.soumettre(f, self.tech)
        self.assertEqual(f.statut, "SOUMISE")

    def test_consommation_du_reactif_et_historique(self):
        f = self.fiche({"phmetre": self.eq.pk, "tampon": {"lot": self.lot.pk, "quantite": "95,5"}})
        fiches.soumettre(f, self.tech)
        self.lot.refresh_from_db()
        self.art.refresh_from_db()
        self.assertEqual((self.lot.quantite_restante, self.art.quantite_stock, self.lot.ouvert), (4.5, 4.5, True))
        s = SortieStock.objects.get(lot=self.lot)
        self.assertEqual((s.type_sortie, s.quantite, s.valide), ("ANALYSE", 95.5, True))
        self.assertTrue(MouvementStock.objects.filter(lot=self.lot, type_mouvement="SORTIE", quantite_apres=4.5, reference_document=f.numero).exists())
        self.assertTrue(Alerte.objects.filter(type_alerte="STOCK_CRITIQUE", traitee=False).exists())
        self.assertEqual(UtilisationMoyen.objects.filter(fiche=f, annulee=False).count(), 2)
        self.assertEqual(UtilisationMoyen.objects.get(equipement=self.eq).analyse, f.analyse)
        # correction : la consommation précédente est recréditée puis remplacée
        fiches.reouvrir(f, self.tech, "Quantité mal saisie")
        fiches.enregistrer(f, self.tech, {"tampon": {"lot": self.lot.pk, "quantite": "10"}})
        fiches.soumettre(f, self.tech)
        self.lot.refresh_from_db()
        self.assertEqual(self.lot.quantite_restante, 90)
        self.assertEqual((UtilisationMoyen.objects.filter(fiche=f, annulee=True).count(), SortieStock.objects.filter(lot=self.lot).count()), (2, 1))
        self.assertTrue(MouvementStock.objects.filter(lot=self.lot, type_mouvement="AJUSTEMENT", quantite=95.5).exists())

    def test_quantite_superieure_au_stock_refusee(self):
        f = self.fiche({"tampon": {"lot": self.lot.pk, "quantite": "120"}})
        with self.assertRaises(ValidationError):
            fiches.soumettre(f, self.tech)
        with self.assertRaisesMessage(ValidationError, "quantité utilisée invalide"):
            fiches.enregistrer(f, self.tech, {"tampon": {"lot": self.lot.pk, "quantite": "-2"}})

    def test_alertes_de_peremption_idempotentes(self):
        Lot.objects.create(article=self.art, numero_lot="VIEUX", quantite_restante=5, date_peremption=AUJ() - timedelta(days=1))
        Lot.objects.create(article=self.art, numero_lot="BIENTOT", quantite_restante=5, date_peremption=AUJ() + timedelta(days=10))
        self.assertEqual(moyens.alerter_peremptions()["alertes_peremption"], 2)
        self.assertEqual(moyens.alerter_peremptions()["alertes_peremption"], 0)
        self.assertEqual(Alerte.objects.get(titre__contains="VIEUX").niveau_priorite, "CRITIQUE")

    def test_api_moyens(self):
        f = self.fiche({"phmetre": self.eq.pk, "tampon": {"lot": self.lot.pk, "quantite": "2"}})
        fiches.soumettre(f, self.tech)
        r = self.as_(self.tech).get(API + f"equipements/{self.eq.pk}/")
        self.assertEqual((r.status_code, r.data["utilisable"], r.data["utilisations"][0]["fiche"]), (200, True, f.numero))
        r = self.c.get(API + "lots/")
        self.assertEqual(r.data[0]["consomme"], "2")
        self.assertEqual(self.c.get(API + f"lots/{self.lot.pk}/").data["utilisations"][0]["quantite"], "2")
        Alerte.objects.create(titre="x", message="x", type_alerte="RUPTURE", niveau_priorite="URGENT")
        self.assertEqual(self.c.post(API + "alertes-stock/", {"id": Alerte.objects.get(titre="x").pk}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.valideur).post(API + "alertes-stock/", {"id": Alerte.objects.get(titre="x").pk}, format="json").status_code, 200)


class ControleQualiteTests(Base):
    def critere(self, valider=True, **kw):
        data = {"code": kw.pop("code", "CQ-TEMOIN"), "libelle": "Témoin pH 7", "methode": self.methode.pk, "type_controle": "TEMOIN", "valeur_cible": "7.00", "tolerance": "0.10", **kw}
        c = controle.creer_critere(self.redacteur, data)
        if valider:
            controle.valider_critere(c, self.valideur)
        return c

    def test_criteres_controles_et_validation(self):
        with self.assertRaisesMessage(ValidationError, "valeur maximale"):
            controle.creer_critere(self.redacteur, {"code": "B", "libelle": "Blanc", "methode": self.methode.pk, "type_controle": "BLANC"})
        c = self.critere(valider=False)
        with self.assertRaisesMessage(ValidationError, "autre personne"):
            controle.valider_critere(c, self.redacteur)
        with self.assertRaisesMessage(ValidationError, "pas validé"):
            controle.enregistrer_controle(self.tech, c, {"valeurs": ["7"]})
        controle.valider_critere(c, self.valideur)
        with self.assertRaisesMessage(ValidationError, "plus modifiable"):
            controle.modifier_critere(c, self.redacteur, {"tolerance": "1"})

    def test_regles_d_evaluation(self):
        t = self.critere()
        self.assertTrue(controle.evaluer(t, ["7.05", "7.07"])["conforme"])
        self.assertFalse(controle.evaluer(t, ["7.2"])["conforme"])
        rel = self.critere(code="REL", tolerance="2", tolerance_relative=True)
        self.assertTrue(controle.evaluer(rel, ["7.13"])["conforme"])
        blanc = self.critere(code="BLANC", type_controle="BLANC", valeur_cible="", tolerance="", valeur_max="0.05")
        self.assertFalse(controle.evaluer(blanc, ["0.06"])["conforme"])
        rep = self.critere(code="REP", type_controle="REPETABILITE", valeur_cible="", tolerance="0.1")
        self.assertEqual(rep.nb_mesures_min, 2)
        with self.assertRaisesMessage(ValidationError, "au moins 2"):
            controle.evaluer(rep, ["7"])
        self.assertTrue(controle.evaluer(rep, ["7.00", "7.10"])["conforme"])
        self.assertFalse(controle.evaluer(rep, ["7.00", "7.11"])["conforme"])
        eil = self.critere(code="EIL", type_controle="EIL", valeur_cible="10", tolerance="0.5", z_max="2")
        r = controle.evaluer(eil, ["11.5"])
        self.assertEqual((r["z_score"], r["conforme"]), (Decimal("3.000"), False))
        self.assertTrue(controle.evaluer(eil, [], "-1.4")["conforme"])

    def test_non_conformite_automatique_et_cloture(self):
        c = self.critere()
        a = self.analyse_en_cours()
        ctl = controle.enregistrer_controle(self.tech, c, {"valeurs": ["7.3"], "analyses": [a.pk]})
        self.assertEqual(ctl.resultat, "NON_CONFORME")
        self.assertRegex(ctl.numero, r"^CQ-\d{4}-\d{4}$")
        s = ctl.non_conformite.suivi_labo
        self.assertEqual((s.origine, s.statut, ctl.non_conformite.essai), ("CONTROLE_QUALITE", "OUVERTE", a.essai))
        self.assertTrue(Notification.objects.filter(user=self.valideur, titre__contains=ctl.non_conformite.numero).exists())
        # la fiche de la série ne peut pas être soumise tant que la NC n'est pas clôturée
        f = fiches.creer_fiche(self.tech, self.gabarit(), a)
        fiches.enregistrer(f, self.tech, self.mesures("7.0", "7.2"))
        with self.assertRaises(ValidationError) as ctx:
            fiches.soumettre(f, self.tech)
        self.assertIn(ctl.numero, " ".join(ctx.exception.detail["anomalies"]))
        with self.assertRaisesMessage(ValidationError, "analyse des causes"):
            controle.cloturer_nc(s, self.valideur, "", True)
        controle.traiter_nc(s, self.valideur, {"analyse_causes": "Électrode encrassée", "gravite": "MAJEURE"})
        with self.assertRaisesMessage(ValidationError, "action corrective"):
            controle.cloturer_nc(s, self.valideur, "", True)
        act = controle.ajouter_action(s, self.valideur, {"type": "CORRECTIVE", "description": "Nettoyage et réétalonnage", "responsable": self.tech.pk})
        with self.assertRaisesMessage(ValidationError, "Toutes les actions"):
            controle.cloturer_nc(s, self.valideur, "", True)
        controle.cloturer_action(act, self.valideur)
        with self.assertRaisesMessage(ValidationError, "efficacité"):
            controle.cloturer_nc(s, self.valideur, "", False)
        controle.cloturer_nc(s, self.valideur, "Contrôle refait conforme", True)
        s.non_conformite.refresh_from_db()
        self.assertEqual((s.statut, ActionQualite.objects.get(pk=act.pk).statut, s.non_conformite.gravite), ("CLOTUREE", "CLOTUREE", "MAJEURE"))
        fiches.soumettre(f, self.tech)
        self.assertEqual(f.statut, "SOUMISE")

    def test_controle_obligatoire_par_serie(self):
        c = self.critere(obligatoire_par_serie=True)
        a = self.analyse_en_cours()
        f = fiches.creer_fiche(self.tech, self.gabarit(), a)
        fiches.enregistrer(f, self.tech, self.mesures("7.0", "7.2"))
        with self.assertRaises(ValidationError) as ctx:
            fiches.soumettre(f, self.tech)
        self.assertIn("Contrôle qualité requis", " ".join(ctx.exception.detail["anomalies"]))
        controle.enregistrer_controle(self.tech, c, {"valeurs": ["7.02"]})
        fiches.soumettre(f, self.tech)

    def test_detection_de_tendance(self):
        c = self.critere(regle_tendance=3, tolerance="0.5")
        for v in ("7.1", "7.2"):
            self.assertEqual(controle.enregistrer_controle(self.tech, c, {"valeurs": [v]}).anomalies, [])
        ctl = controle.enregistrer_controle(self.tech, c, {"valeurs": ["7.05"]})
        self.assertEqual((ctl.resultat, ctl.anomalies), ("CONFORME", ["Tendance : 3 contrôles consécutifs au-dessus de la cible"]))
        carte = controle.carte(c)
        self.assertEqual((len(carte["points"]), carte["limites"]), (3, {"cible": "7", "min": "6.5", "max": "7.5"}))

    def test_api_qualite_et_droits(self):
        r = self.as_(self.tech).post(API + "criteres/", {"code": "X", "libelle": "X", "methode": self.methode.pk, "type_controle": "BLANC", "valeur_max": "1"}, format="json")
        self.assertEqual(r.status_code, 403)
        r = self.as_(self.redacteur).post(API + "criteres/", {"code": "cq-1", "libelle": "Blanc", "methode": self.methode.pk, "type_controle": "BLANC", "valeur_max": "0,05"}, format="json")
        self.assertEqual((r.status_code, r.data["valeur_max"]), (201, "0.05"))
        cid = r.data["id"]
        self.assertEqual(self.as_(self.valideur).post(API + f"criteres/{cid}/valider/", format="json").data["statut"], "VALIDE")
        r = self.as_(self.tech).post(API + "controles/evaluer/", {"critere": cid, "valeurs": ["0.08"]}, format="json")
        self.assertFalse(r.data["conforme"])
        self.assertEqual(ControleQualite.objects.count(), 0)
        r = self.c.post(API + "controles/", {"critere": cid, "valeurs": ["0.08"]}, format="json")
        self.assertEqual((r.status_code, r.data["resultat"]), (201, "NON_CONFORME"))
        sid = r.data["nc_suivi"]
        self.assertEqual(self.c.patch(API + f"non-conformites/{sid}/", {"analyse_causes": "x"}, format="json").status_code, 403)
        r = self.c.post(API + "non-conformites/", {"description": "Étuve à 110 °C au lieu de 105 °C", "origine": "EQUIPEMENT"}, format="json")
        self.assertEqual((r.status_code, r.data["statut"]), (201, "OUVERTE"))
        self.assertEqual(len(self.as_(self.valideur).get(API + "non-conformites/?statut=OUVERTE").data), 2)
        r = self.c.get(API + "synthese/")
        self.assertEqual((r.data["controles_non_conformes_mois"], r.data["nc_ouvertes"]), (1, 2))
        self.assertEqual(SuiviNonConformite.objects.count(), 2)
        self.assertEqual(CritereControle.objects.get(pk=cid).code, "CQ-1")
