from datetime import date, timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from core.models import Direction
from daaf_finance.models import Recette
from facturation.models import Facture
from referentiels.models import ExerciceBudgetaire, Parametre, Tiers
from workflow import engine
from workflow.tests import creer

from . import services
from .models import Devis, Prestation, Tarif, TitreRecette

API = "/api/finance/recettes/"


class RevenueBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf_dir = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.ac = Direction.objects.get(nom="Agence comptable")
        cls.tech = Direction.objects.create(nom="Direction technique test")
        cls.daaf = creer("daaf", "DIRECTEUR", cls.daaf_dir)
        cls.resp = creer("resp", "CHEF_SERVICE", cls.sf)
        cls.agent_sf = creer("agentsf", "AGENT", cls.sf)
        cls.ac_dir = creer("acdir", "DIRECTEUR", cls.ac)
        cls.chef = creer("chef", "DIRECTEUR", cls.tech)
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)
        cls.client_tiers = Tiers.objects.create(raison_sociale="Client Formation SA", type_tiers="CLIENT")
        cls.presta = Prestation.objects.create(libelle="Formation sécurité", categorie="FORMATION", direction=cls.tech, unite="jour")
        Tarif.objects.create(prestation=cls.presta, date_effet=date(2020, 1, 1), montant_ht=Decimal("100000"))

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def titre_pris_en_charge(self, ttc_ht=100000):
        ligne = [{"prestation": self.presta.pk, "quantite": 1, "prix_unitaire_ht": ttc_ht}]
        d = services.creer_devis(self.chef, tiers=self.client_tiers, direction=self.tech, objet="Session de formation", lignes=ligne)
        services.soumettre_devis(d, self.chef)
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        for etat in ("ENVOYE", "ACCEPTE"):
            services.transition_devis(d, (d.statut,), etat)
        t = services.emettre_depuis_devis(d, self.resp)
        services.transmettre([t], self.resp)
        services.prendre_en_charge(t, self.ac_dir)
        t.refresh_from_db()
        return t


class CalculTests(RevenueBase):
    def test_calcul_remise_tva_et_historique_des_tarifs(self):
        _, tot = services.calculer([{"prestation": self.presta.pk, "quantite": 3, "remise_pct": 10}])
        self.assertEqual((tot["montant_ht"], tot["montant_tva"], tot["montant_ttc"], tot["montant_remise"]), (Decimal("270000"), Decimal("48600"), Decimal("318600"), Decimal("30000")))
        Tarif.objects.create(prestation=self.presta, date_effet=date.today() + timedelta(days=10), montant_ht=Decimal("150000"))
        self.assertEqual(self.presta.tarif_a(), Decimal("100000"))  # le nouveau tarif n'est pas encore en vigueur
        self.assertEqual(self.presta.tarif_a(date.today() + timedelta(days=11)), Decimal("150000"))
        self.presta.tva_taux = Decimal("0")  # exonérée
        self.presta.save()
        _, tot = services.calculer([{"prestation": self.presta.pk, "quantite": 1}])
        self.assertEqual(tot["montant_ttc"], Decimal("100000"))
        with self.assertRaises(ValidationError):
            services.calculer([{"libelle": "Sans tarif"}])  # ni prestation ni prix

    def test_api_calculer(self):
        r = self.as_(self.chef).post(API + "calculer/", {"lignes": [{"prestation": self.presta.pk, "quantite": 2}]}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Decimal(str(r.data["totaux"]["montant_ttc"])), Decimal("236000"))
        self.assertEqual(self.as_(self.agent).post(API + "calculer/", {"lignes": []}, format="json").status_code, 403)


class ChaineRecetteTests(RevenueBase):
    def test_du_devis_a_l_encaissement(self):
        ligne = {"prestation": self.presta.pk, "quantite": 2, "remise_pct": 0}
        c = self.as_(self.chef)
        r = c.post(API + "devis/", {"tiers": self.client_tiers.pk, "direction": self.tech.pk, "objet": "Formation incendie", "lignes_saisie": [ligne]}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        did = r.data["id"]
        self.assertEqual(Decimal(r.data["montant_ttc"]), Decimal("236000"))
        agir = lambda user, action, **kw: self.as_(user).post(f"{API}devis/{did}/agir/", {"action": action, **kw}, format="json")
        self.assertEqual(agir(self.chef, "soumettre").status_code, 200)
        self.assertEqual(agir(self.chef, "envoyer").status_code, 403)  # pas encore validé
        d = Devis.objects.get(pk=did)
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        self.assertEqual(agir(self.chef, "envoyer").status_code, 200)
        self.assertEqual(agir(self.chef, "accepter").status_code, 200)
        self.assertEqual(agir(self.chef, "emettre").status_code, 403)  # l'émission relève du pôle financier
        r = agir(self.resp, "emettre")
        self.assertEqual(r.status_code, 200, r.content)
        t = TitreRecette.objects.get(devis_id=did)
        self.assertEqual((t.statut, t.montant_ttc), ("EMIS", Decimal("236000")))
        self.assertEqual(t.date_echeance, date.today() + timedelta(days=30))
        self.assertTrue(Recette.objects.filter(reference=t.numero, statut="EMISE").exists())  # KPI DAAF
        # transmission par bordereau, puis prise en charge réservée à l'Agence comptable
        r = self.as_(self.resp).post(API + "titres/transmettre/", {"titres": [t.pk]}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        tagir = lambda user, action, **kw: self.as_(user).post(f"{API}titres/{t.pk}/agir/", {"action": action, **kw}, format="json")
        self.assertEqual(tagir(self.resp, "prendre_en_charge").status_code, 403)
        self.assertEqual(tagir(self.ac_dir, "prendre_en_charge").status_code, 200)
        # le paiement doit solder le titre, sauf acompte autorisé
        self.assertEqual(tagir(self.ac_dir, "encaisser", montant="100000", mode="VIREMENT").status_code, 400)
        self.assertEqual(tagir(self.resp, "autoriser_acompte").status_code, 200)
        self.assertEqual(tagir(self.resp, "encaisser", montant="100000").status_code, 403)  # le Service financier n'encaisse pas
        r = tagir(self.ac_dir, "encaisser", montant="100000", mode="CHEQUE", reference="CHQ-1")
        self.assertEqual(r.data["statut"], "ENCAISSE_PARTIEL")
        self.assertEqual(tagir(self.ac_dir, "encaisser", montant="999999999").status_code, 400)
        r = tagir(self.ac_dir, "encaisser", montant="136000", mode="VIREMENT", reference="VIR-2")
        self.assertEqual(r.data["statut"], "ENCAISSE")
        self.assertEqual(Decimal(r.data["reste_a_encaisser"]), 0)
        self.assertTrue(Recette.objects.filter(reference=t.numero, statut="ENCAISSEE").exists())
        # reçu PDF
        enc = t.encaissements.first()
        pdf = self.as_(self.resp).get(f"{API}encaissements/{enc.pk}/recu/")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertTrue(enc.numero_recu.startswith("REC-"))

    def test_rejet_agence_comptable_et_annulation(self):
        d = services.creer_devis(self.chef, tiers=self.client_tiers, direction=self.tech, objet="X", lignes=[{"libelle": "Prestation", "quantite": 1, "prix_unitaire_ht": 50000}])
        services.soumettre_devis(d, self.chef)
        engine.decider(d.instance_validation, self.daaf, "APPROUVE")
        d.refresh_from_db()
        services.transition_devis(d, ("VALIDE",), "ENVOYE")
        services.transition_devis(d, ("ENVOYE",), "ACCEPTE")
        t = services.emettre_depuis_devis(d, self.resp)
        services.transmettre([t], self.resp)
        with self.assertRaises(ValidationError):
            services.rejeter_ac(t, self.ac_dir, "")
        services.rejeter_ac(t, self.ac_dir, "Pièce manquante")
        services.reprendre(t)
        services.annuler_titre(t, self.resp, "Devis à rééditer")
        d.refresh_from_db()
        t.refresh_from_db()
        self.assertEqual((t.statut, d.statut), ("ANNULE", "ACCEPTE"))  # le devis peut être refacturé
        self.assertFalse(Recette.objects.filter(reference=t.numero).exists())

    def test_titre_manuel_valide_par_la_daaf(self):
        t = services.creer_titre_manuel(self.resp, tiers=self.client_tiers, direction=self.tech, libelle="Location de salle", montant_ht=200000)
        self.assertEqual((t.statut, t.montant_ttc), ("BROUILLON", Decimal("236000")))
        with self.assertRaises(ValidationError):
            services.soumettre_titre(t, self.daaf)  # la DAAF valide, elle ne soumet pas
        services.soumettre_titre(t, self.resp)
        engine.decider(t.instance_validation, self.daaf, "APPROUVE")
        t.refresh_from_db()
        self.assertEqual(t.statut, "EMIS")
        with self.assertRaises(ValidationError):
            services.creer_titre_manuel(self.agent_sf, tiers=self.client_tiers, direction=self.tech, libelle="x", montant_ht=1)


class AvoirEtCreancesTests(RevenueBase):
    def test_avoir(self):
        t = self.titre_pris_en_charge()  # 118 000 TTC
        with self.assertRaises(ValidationError):
            services.demander_avoir(t, self.daaf, 1000, "m")  # la DAAF ne soumet pas
        with self.assertRaises(ValidationError):
            services.demander_avoir(t, self.resp, 200000, "m")  # > reste
        a = services.demander_avoir(t, self.resp, 18000, "Geste commercial")
        with self.assertRaises(ValidationError):
            services.demander_avoir(t, self.resp, 101000, "m")  # les avoirs en attente sont déduits
        self.assertEqual(t.reste_a_encaisser, Decimal("118000"))  # rien n'est appliqué avant validation
        engine.decider(a.instance_validation, self.daaf, "APPROUVE")
        t.refresh_from_db()
        self.assertEqual((t.montant_avoirs, t.reste_a_encaisser), (Decimal("18000"), Decimal("100000")))
        a2 = services.demander_avoir(t, self.resp, 100000, "Annulation de la prestation")
        engine.decider(a2.instance_validation, self.daaf, "APPROUVE")
        t.refresh_from_db()
        self.assertEqual(t.statut, "ANNULE")  # avoir intégral sans encaissement
        self.assertFalse(Recette.objects.filter(reference=t.numero).exists())

    def test_creances_et_relances(self):
        t = self.titre_pris_en_charge()
        self.assertEqual(services.relances_a_faire(), [])  # pas échu
        with self.assertRaises(ValidationError):
            services.enregistrer_relance(t, self.resp, 1, "EMAIL")
        t.date_echeance = date.today() - timedelta(days=10)
        t.save()
        r = services.relances_a_faire()
        self.assertEqual((len(r), r[0]["niveau"], r[0]["jours_retard"]), (1, 1, 10))
        self.assertIn(t.numero, r[0]["message"])
        services.enregistrer_relance(t, self.resp, 1, "EMAIL")
        self.assertEqual(services.relances_a_faire(), [])  # niveau 2 seulement après 21 jours
        t.date_echeance = date.today() - timedelta(days=25)
        t.save()
        self.assertEqual(services.relances_a_faire()[0]["niveau"], 2)
        cre = services.creances()
        self.assertEqual(cre["total"], Decimal("118000"))
        self.assertEqual({x["tranche"]: x["montant"] for x in cre["tranches"]}["1-30 j"], Decimal("118000"))
        services.sync_kpi(t)
        self.assertEqual(Recette.objects.get(reference=t.numero).statut, "IMPAYEE")
        d = self.as_(self.resp).get(API + "dashboard/").data
        self.assertEqual(d["relances_a_faire"], 1)  # la relance de niveau 2 est due (25 jours de retard)
        self.assertEqual(self.as_(self.resp).get(API + "creances/?fmt=xlsx")["Content-Type"].split(";")[0], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def test_statistiques(self):
        t = self.titre_pris_en_charge()
        services.encaisser(t, self.ac_dir, Decimal("118000"), mode="ESPECES")
        s = services.statistiques(self.ex)
        self.assertEqual((s["emis"], s["encaisse"], s["taux_recouvrement"]), (Decimal("118000"), Decimal("118000"), 100.0))
        self.assertEqual(s["par_prestation"][0]["prestation"], "Formation sécurité")
        self.assertEqual(s["par_mode"][0]["mode"], "Espèces")


class FacturesLaboTests(RevenueBase):
    def facture(self, statut="PAYEE"):
        from django.contrib.auth.models import User
        u = User.objects.create_user("clientlabo", email="c@x.ci", password="x")
        Direction.objects.get_or_create(nom="Direction des Essais et Analyses de Laboratoire", defaults={"type_direction": "direction"})
        return Facture.objects.create(numero="FAC-T-1", client=u, montant_ht=100000, montant_ttc=118000, statut=statut, mode_paiement="CHEQUE",
                                      reference_paiement="CHQ-LABO", date_paiement=date.today(), paiement_valide=True)

    def test_rattachement_manuel_idempotent(self):
        f = self.facture()
        t = services.titre_depuis_facture(f)
        self.assertEqual((t.source, t.statut, t.montant_ttc), ("FACTURE_LABO", "ENCAISSE", Decimal("118000")))
        self.assertEqual(t.encaissements.get().mode, "CHEQUE")
        self.assertEqual(services.titre_depuis_facture(f).pk, t.pk)
        self.assertEqual(TitreRecette.objects.count(), 1)  # aucun doublon

    def test_facture_engagee_donne_un_titre_a_recouvrer(self):
        t = services.titre_depuis_facture(self.facture("ENGAGEE"))
        self.assertEqual((t.statut, t.encaissements.count()), ("PRIS_EN_CHARGE", 0))

    def test_signal_desactive_par_defaut_puis_active(self):
        f = self.facture("EN_ATTENTE")
        f.statut = "PAYEE"
        f.save()
        self.assertEqual(TitreRecette.objects.count(), 0)  # option désactivée : le circuit labo reste inchangé
        Parametre.objects.filter(cle="titres_auto_factures").update(valeur="true")
        f.save()
        self.assertEqual(TitreRecette.objects.count(), 1)
        self.assertEqual(TitreRecette.objects.get().statut, "ENCAISSE")

    def test_commande_de_rattrapage(self):
        self.facture()
        call_command("generer_titres_factures", verbosity=0)
        call_command("generer_titres_factures", verbosity=0)
        self.assertEqual(TitreRecette.objects.count(), 1)


class DroitsTests(RevenueBase):
    def test_visibilite_et_droits(self):
        d = services.creer_devis(self.chef, tiers=self.client_tiers, direction=self.tech, objet="X", lignes=[{"libelle": "L", "quantite": 1, "prix_unitaire_ht": 1000}])
        self.assertEqual(self.as_(self.agent).get(API + "devis/").status_code, 403)  # simple agent : pas d'accès
        self.assertEqual(len(self.as_(self.chef).get(API + "devis/").data), 1)
        autre = creer("autrechef", "DIRECTEUR", Direction.objects.create(nom="Autre direction"))
        self.assertEqual(len(self.as_(autre).get(API + "devis/").data), 0)
        self.assertEqual(self.c.get(f"{API}devis/{d.pk}/").status_code, 404)
        self.assertEqual(self.as_(self.chef).get(API + "creances/").status_code, 403)  # réservé au pôle financier
        self.assertEqual(self.as_(self.chef).get(API + "titres/export/").status_code, 403)
        # un responsable ne peut pas établir un devis pour une autre direction
        r = self.as_(autre).post(API + "devis/", {"tiers": self.client_tiers.pk, "direction": self.tech.pk, "objet": "x", "lignes_saisie": [{"libelle": "L", "quantite": 1, "prix_unitaire_ht": 10}]}, format="json")
        self.assertEqual(r.status_code, 400)
        # catalogue : lecture pour les responsables, écriture pour le pôle financier
        self.assertEqual(self.as_(self.chef).get(API + "prestations/").status_code, 200)
        self.assertEqual(self.as_(self.chef).post(API + "prestations/", {"libelle": "x", "direction": self.tech.pk}, format="json").status_code, 403)
        r = self.as_(self.resp).post(API + "prestations/", {"libelle": "Étalonnage", "direction": self.tech.pk, "categorie": "ETALONNAGE"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        r = self.c.post(f"{API}prestations/{r.data['id']}/tarifs/", {"date_effet": "2026-01-01", "montant_ht": "75000"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
