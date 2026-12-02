import io
from datetime import date, timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from budget.models import LigneBudgetaire, MouvementExecution
from comptabilite_caisse.models import Caisse
from comptabilite_tresorerie.models import CompteBancaire, MouvementBancaire, RapprochementBancaire
from core.models import Direction
from referentiels.models import ExerciceBudgetaire, Parametre, Tiers
from revenue.models import Encaissement, TitreRecette
from workflow.tests import creer

from . import services
from .models import LiaisonFlux

API = "/api/finance/tresorerie/"
AUJ = date.today()


class TresoBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_daaf_lot1", "--sans-tiers", verbosity=0)
        cls.daaf_dir = Direction.objects.get(nom="Direction Administrative et Financière - DAAF")
        cls.sf = Direction.objects.get(nom="DAAF — Service financier")
        cls.ac = Direction.objects.get(nom="Agence comptable")
        cls.tech = Direction.objects.create(nom="Direction technique test")
        cls.daaf = creer("daaf", "DIRECTEUR", cls.daaf_dir)
        cls.resp = creer("resp", "CHEF_SERVICE", cls.sf)
        cls.acdir = creer("acdir", "DIRECTEUR", cls.ac)
        cls.agent_ac = creer("agentac", "AGENT", cls.ac)
        cls.agent = creer("agent", "AGENT", cls.tech)
        cls.compte = CompteBancaire.objects.create(nom_banque="Banque Test", numero_compte="CI001", solde_initial=Decimal("1000000"))
        cls.caisse = Caisse.objects.create(nom="Caisse principale", solde_initial=Decimal("100000"), plafond=Decimal("500000"), responsable=cls.agent_ac)
        cls.ex = ExerciceBudgetaire.objects.get(est_courant=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def mvt(self, sens, montant, jours=0, ref="", libelle="", compte=None):
        return services.mouvement_bancaire(self.acdir, compte or self.compte, sens, montant, AUJ - timedelta(days=jours), libelle, ref)


class MouvementsTests(TresoBase):
    def test_soldes_droits_et_controles(self):
        self.mvt("CREDIT", 500000)
        self.mvt("DEBIT", 200000)
        self.assertEqual(services.solde_compte(self.compte), Decimal("1300000"))
        body = {"compte": self.compte.pk, "type_mouvement": "CREDIT", "montant": "1000", "date_mouvement": str(AUJ), "libelle": "x"}
        self.assertEqual(self.as_(self.resp).get(API + "mouvements/").status_code, 200)  # vision du Service financier
        self.assertEqual(self.as_(self.resp).post(API + "mouvements/", body, format="json").status_code, 403)  # l'AC conserve les opérations
        self.assertEqual(self.as_(self.agent).get(API + "mouvements/").status_code, 403)
        self.assertEqual(self.as_(self.acdir).post(API + "mouvements/", body, format="json").status_code, 201)
        for mauvais in ({"montant": "0"}, {"montant": "-5"}, {"date_mouvement": str(AUJ + timedelta(days=2))}, {"type_mouvement": "XX"}):
            self.assertEqual(self.c.post(API + "mouvements/", {**body, **mauvais}, format="json").status_code, 400, mauvais)

    def test_suppression_limitee(self):
        m = self.mvt("CREDIT", 1000)
        self.assertEqual(self.as_(self.acdir).delete(f"{API}mouvements/{m.pk}/").status_code, 204)
        m2 = services.mouvement_bancaire(self.acdir, self.compte, "CREDIT", 1000, source="ENCAISSEMENT")
        self.assertEqual(self.c.delete(f"{API}mouvements/{m2.pk}/").status_code, 400)

    def test_compte_solde_initial_fige(self):
        self.mvt("CREDIT", 10)
        r = self.as_(self.acdir).patch(f"{API}comptes/{self.compte.pk}/", {"solde_initial": "5"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.c.patch(f"{API}comptes/{self.compte.pk}/", {"seuil_alerte": "100000"}, format="json").status_code, 200)


class CaissesEtVirementsTests(TresoBase):
    def test_caisse_regles(self):
        with self.assertRaises(ValidationError):
            services.mouvement_caisse(self.acdir, self.caisse, "SORTIE", 200000)  # > encaisse
        with self.assertRaises(ValidationError):
            services.mouvement_caisse(self.acdir, self.caisse, "ENTREE", 450000)  # dépasse le plafond (500 000)
        services.mouvement_caisse(self.acdir, self.caisse, "ENTREE", 300000)
        self.assertEqual(services.solde_caisse(self.caisse), Decimal("400000"))
        # le responsable désigné de la caisse peut y saisir ; un autre agent non
        body = {"caisse": self.caisse.pk, "type_mouvement": "SORTIE", "montant": "50000", "motif": "Fournitures"}
        self.assertEqual(self.as_(self.agent_ac).post(API + "mouvements-caisse/", body, format="json").status_code, 201)
        self.assertEqual(self.as_(self.agent).post(API + "mouvements-caisse/", body, format="json").status_code, 403)

    def test_arrete_de_caisse(self):
        with self.assertRaises(ValidationError):
            services.arreter_caisse(self.acdir, self.caisse, 90000)  # écart sans explication
        a = services.arreter_caisse(self.acdir, self.caisse, 90000, "Billet de 10 000 manquant")
        self.assertEqual((a.solde_theorique, a.ecart), (Decimal("100000"), Decimal("-10000")))
        self.assertEqual(services.arreter_caisse(self.acdir, self.caisse, 100000).ecart, 0)

    def test_virement_interne(self):
        services.virement_interne(self.acdir, 40000, motif="Approvisionnement de caisse", compte_source=self.compte, caisse_cible=self.caisse)
        self.assertEqual(services.solde_compte(self.compte), Decimal("960000"))
        self.assertEqual(services.solde_caisse(self.caisse), Decimal("140000"))
        with self.assertRaises(ValidationError):
            services.virement_interne(self.acdir, 1, compte_source=self.compte, compte_cible=self.compte)
        with self.assertRaises(ValidationError):
            services.virement_interne(self.acdir, 1, compte_source=self.compte)  # pas de cible
        with self.assertRaises(ValidationError):
            services.virement_interne(self.acdir, 999999, caisse_source=self.caisse, compte_cible=self.compte)  # encaisse insuffisante
        self.assertEqual(services.solde_caisse(self.caisse), Decimal("140000"))  # rien n'a bougé après l'échec


class FluxTests(TresoBase):
    def encaissement(self, mode="VIREMENT", montant=300000):
        tiers = Tiers.objects.create(raison_sociale="Client Flux", type_tiers="CLIENT")
        t = TitreRecette.objects.create(exercice=self.ex, tiers=tiers, direction=self.tech, libelle="Prestation", montant_ttc=montant, montant_ht=montant, statut="PRIS_EN_CHARGE",
                                        date_echeance=AUJ + timedelta(days=10))
        return Encaissement.objects.create(titre=t, montant=montant, mode=mode, reference="VIR-X", saisi_par=self.acdir)

    def paiement(self):
        ligne = LigneBudgetaire.objects.create(exercice=self.ex, libelle="L", direction=self.tech)
        return MouvementExecution.objects.create(ligne=ligne, type_mouvement="PAIEMENT", montant=120000, date_mouvement=AUJ, reference="DEP-1", libelle="Fournitures")

    def test_rattachement(self):
        e, p, esp = self.encaissement(), self.paiement(), self.encaissement("ESPECES", 50000)
        bc = self.encaissement("BON_COMMANDE", 10)  # un bon de commande n'est pas un flux de trésorerie
        flux = services.flux_a_rattacher()
        self.assertEqual(len(flux), 3)
        self.assertNotIn(("ENCAISSEMENT", bc.pk), [(f["flux_type"], f["flux_id"]) for f in flux])
        self.assertEqual(next(f for f in flux if f["flux_id"] == esp.pk and f["flux_type"] == "ENCAISSEMENT")["suggestion"], "caisse")
        c = self.as_(self.acdir)
        self.assertEqual(c.post(API + "flux/", {"flux_type": "ENCAISSEMENT", "flux_id": e.pk, "compte": self.compte.pk}, format="json").status_code, 201)
        self.assertEqual(c.post(API + "flux/", {"flux_type": "ENCAISSEMENT", "flux_id": e.pk, "compte": self.compte.pk}, format="json").status_code, 400)  # déjà rattaché
        self.assertEqual(c.post(API + "flux/", {"flux_type": "PAIEMENT", "flux_id": p.pk, "compte": self.compte.pk}, format="json").status_code, 201)
        self.assertEqual(c.post(API + "flux/", {"flux_type": "ENCAISSEMENT", "flux_id": esp.pk, "caisse": self.caisse.pk}, format="json").status_code, 201)
        self.assertEqual(services.solde_compte(self.compte), Decimal("1000000") + 300000 - 120000)
        self.assertEqual(services.solde_caisse(self.caisse), Decimal("150000"))
        self.assertEqual(LiaisonFlux.objects.count(), 3)
        self.assertEqual(self.as_(self.resp).post(API + "flux/", {"flux_type": "PAIEMENT", "flux_id": 1, "compte": self.compte.pk}, format="json").status_code, 403)


CSV = ("Date;Libellé;Référence;Débit;Crédit\n"
       "{d3};VIREMENT RECU CLIENT;VIR1;;500 000\n"
       "{d2};CHEQUE 0099;CHQ9;200 000;\n"
       "{d1};FRAIS DE TENUE DE COMPTE;;5 000;\n")


class RapprochementTests(TresoBase):
    def csv(self, texte=None):
        t = (texte or CSV).format(d3=(AUJ - timedelta(days=3)).strftime("%d/%m/%Y"), d2=(AUJ - timedelta(days=2)).strftime("%d/%m/%Y"), d1=(AUJ - timedelta(days=1)).strftime("%d/%m/%Y"))
        return SimpleUploadedFile("releve.csv", t.encode("utf-8"), content_type="text/csv")

    def importer(self, **kw):
        return self.as_(self.acdir).post(API + "releves/importer/", {"compte": self.compte.pk, "fichier": self.csv(), "solde_final": "1295000", **kw}, format="multipart")

    def preparer_livres(self):
        self.mvt("CREDIT", 500000, 3, "VIR1", "Virement client")
        self.mvt("DEBIT", 200000, 2, "CHQ9", "Chèque fournisseur")
        self.mvt("DEBIT", 50000, 1, "CHQ10", "Chèque en circulation")  # non encore passé en banque

    def test_import_et_rapprochement_complet(self):
        self.preparer_livres()
        r = self.importer()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data["importees"], r.data["rapprochees_automatiquement"]), (3, 2))  # le chèque en circulation n'est pas sur le relevé
        rid = r.data["id"]
        # doublon : ré-importer le même fichier n'ajoute rien
        again = self.importer()
        self.assertEqual(again.status_code, 400)
        self.assertIn("doublon", str(again.data))
        det = self.as_(self.acdir).get(f"{API}releves/{rid}/").data
        self.assertEqual(det["rapprochement"]["lignes_a_traiter"], 1)
        # impossible de valider tant qu'une ligne reste à traiter
        self.assertEqual(self.c.post(f"{API}releves/{rid}/valider/", {}, format="json").status_code, 400)
        frais = next(l for l in det["lignes"] if l["statut"] == "A_TRAITER")
        self.assertEqual(self.c.post(f"{API}lignes-releve/{frais['id']}/agir/", {"action": "creer_mouvement", "libelle": "Frais bancaires"}, format="json").status_code, 200)
        det = self.c.get(f"{API}releves/{rid}/").data
        self.assertEqual(Decimal(str(det["rapprochement"]["ecart_residuel"])), 0)
        self.assertEqual(Decimal(str(det["rapprochement"]["debits_en_suspens"])), Decimal("50000"))
        # la DAAF/le Service financier voient mais ne valident pas
        self.assertEqual(self.as_(self.resp).post(f"{API}releves/{rid}/valider/", {}, format="json").status_code, 403)
        v = self.as_(self.acdir).post(f"{API}releves/{rid}/valider/", {}, format="json")
        self.assertEqual((v.status_code, v.data["statut"]), (200, "VALIDE"))
        self.assertEqual(MouvementBancaire.objects.filter(compte=self.compte, rapproche=True).count(), 3)
        self.assertEqual(MouvementBancaire.objects.filter(compte=self.compte, rapproche=False).count(), 1)  # le chèque en circulation reste en suspens
        self.assertTrue(RapprochementBancaire.objects.filter(compte=self.compte, valide=True).exists())  # KPI comptabilité existants
        self.assertEqual(self.c.post(f"{API}releves/{rid}/valider/", {}, format="json").status_code, 400)  # déjà validé

    def test_ecart_residuel_refuse_ou_motive(self):
        self.preparer_livres()
        r = self.as_(self.acdir).post(API + "releves/importer/", {"compte": self.compte.pk, "fichier": self.csv(), "solde_final": "1290000"}, format="multipart")  # solde erroné de 5 000
        rid = r.data["id"]
        l = self.c.get(f"{API}releves/{rid}/").data["lignes"]
        frais = next(x for x in l if x["statut"] == "A_TRAITER")
        self.c.post(f"{API}lignes-releve/{frais['id']}/agir/", {"action": "creer_mouvement"}, format="json")
        self.assertEqual(self.c.post(f"{API}releves/{rid}/valider/", {}, format="json").status_code, 400)
        self.assertEqual(self.c.post(f"{API}releves/{rid}/valider/", {"avec_ecart": True}, format="json").status_code, 400)  # motif obligatoire
        v = self.c.post(f"{API}releves/{rid}/valider/", {"avec_ecart": True, "commentaire": "Écart en cours d'instruction auprès de la banque"}, format="json")
        self.assertEqual((v.status_code, v.data["statut"]), (200, "VALIDE_AVEC_ECART"))

    def test_lien_manuel_et_ecart_justifie(self):
        self.mvt("CREDIT", 500000, 3, "AUTRE", "Virement client")
        self.mvt("DEBIT", 200000, 8, "CHQ9", "Chèque trop ancien")  # hors fenêtre de ±5 jours : pas d'association automatique
        r = self.importer()
        rid = r.data["id"]
        self.assertEqual(r.data["rapprochees_automatiquement"], 1)
        lignes = self.c.get(f"{API}releves/{rid}/").data["lignes"]
        cheque = next(x for x in lignes if x["libelle"].startswith("CHEQUE"))
        cands = self.c.get(f"{API}lignes-releve/{cheque['id']}/candidats/").data
        self.assertEqual(len(cands), 1)
        self.assertEqual(self.c.post(f"{API}lignes-releve/{cheque['id']}/agir/", {"action": "lier", "mouvement": cands[0]["id"]}, format="json").status_code, 200)
        # un mouvement ne peut être lié à deux lignes
        autre = next(x for x in lignes if x["libelle"].startswith("FRAIS"))
        self.assertEqual(self.c.post(f"{API}lignes-releve/{autre['id']}/agir/", {"action": "lier", "mouvement": cands[0]["id"]}, format="json").status_code, 400)
        self.assertEqual(self.c.post(f"{API}lignes-releve/{autre['id']}/agir/", {"action": "ecart"}, format="json").status_code, 400)  # commentaire requis
        self.assertEqual(self.c.post(f"{API}lignes-releve/{autre['id']}/agir/", {"action": "ecart", "commentaire": "Frais contestés"}, format="json").status_code, 200)
        self.assertEqual(self.c.post(f"{API}lignes-releve/{cheque['id']}/agir/", {"action": "delier"}, format="json").data["statut"], "A_TRAITER")

    def test_fichiers_invalides_et_excel(self):
        c = self.as_(self.acdir)
        r = c.post(API + "releves/importer/", {"compte": self.compte.pk, "fichier": SimpleUploadedFile("x.csv", b"Colonne1;Colonne2\n1;2\n")}, format="multipart")
        self.assertEqual(r.status_code, 400)
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.append(["Date", "Libellé", "Montant"])
        ws.append([AUJ - timedelta(days=2), "VERSEMENT ESPECES", 75000])
        ws.append([AUJ - timedelta(days=1), "PRELEVEMENT", -12000])
        buf = io.BytesIO()
        wb.save(buf)
        r = c.post(API + "releves/importer/", {"compte": self.compte.pk, "fichier": SimpleUploadedFile("releve.xlsx", buf.getvalue())}, format="multipart")
        self.assertEqual((r.status_code, r.data["importees"]), (201, 2))
        det = c.get(f"{API}releves/{r.data['id']}/").data
        sens = {l["libelle"]: (l["sens"], Decimal(str(l["montant"]))) for l in det["lignes"]}
        self.assertEqual(sens["VERSEMENT ESPECES"], ("CREDIT", Decimal("75000")))
        self.assertEqual(sens["PRELEVEMENT"], ("DEBIT", Decimal("12000")))
        self.assertEqual(self.as_(self.resp).post(API + "releves/importer/", {"compte": self.compte.pk, "fichier": SimpleUploadedFile("x.csv", b"a")}, format="multipart").status_code, 403)


class PrevisionsEtAlertesTests(TresoBase):
    def test_projection_et_besoin_de_financement(self):
        Parametre.objects.filter(cle="seuil_tresorerie_minimum").update(valeur="1000000")
        self.compte.solde_initial = Decimal("500000")
        self.compte.save()
        tiers = Tiers.objects.create(raison_sociale="Client", type_tiers="CLIENT")
        TitreRecette.objects.create(exercice=self.ex, tiers=tiers, direction=self.tech, libelle="T", montant_ht=1000000, montant_ttc=1000000, statut="PRIS_EN_CHARGE", date_echeance=AUJ + timedelta(days=10))
        Caisse.objects.update(solde_initial=0)
        c = self.as_(self.resp)  # la prévision relève de la DAAF / du Service financier
        r = c.post(API + "previsions/", {"sens": "DECAISSEMENT", "date_prevue": str(AUJ + timedelta(days=20)), "montant": "3000000", "libelle": "Impôts et taxes"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        p = c.get(API + "projection/").data
        self.assertEqual(Decimal(str(p["solde_initial"])), Decimal("500000"))
        self.assertEqual(Decimal(str(p["total_encaissements"])), Decimal("1000000"))
        self.assertEqual(Decimal(str(p["total_decaissements"])), Decimal("3000000"))
        self.assertEqual(Decimal(str(p["solde_minimum"])), Decimal("-1500000"))
        self.assertEqual(Decimal(str(p["besoin_de_financement"])), Decimal("2500000"))
        self.assertIsNotNone(p["premier_manque"])
        # la saisie prévisionnelle est interdite à un agent hors pôle financier
        self.assertEqual(self.as_(self.agent).post(API + "previsions/", {"sens": "DECAISSEMENT", "date_prevue": str(AUJ), "montant": "1", "libelle": "x"}, format="json").status_code, 403)

    def test_titre_echu_attendu_apres_le_delai_de_retard(self):
        tiers = Tiers.objects.create(raison_sociale="Mauvais payeur", type_tiers="CLIENT")
        TitreRecette.objects.create(exercice=self.ex, tiers=tiers, direction=self.tech, libelle="T", montant_ht=200000, montant_ttc=200000, statut="PRIS_EN_CHARGE", date_echeance=AUJ - timedelta(days=20))
        items = services.echeancier(AUJ, AUJ + timedelta(days=60))
        assert len(items) == 1 and items[0]["certitude"] == "ECHU" and items[0]["date"] == AUJ + timedelta(days=30)

    def test_alertes(self):
        self.compte.seuil_alerte = Decimal("2000000")
        self.compte.save()
        services.mouvement_caisse(self.acdir, self.caisse, "ENTREE", 300000)
        self.caisse.plafond = Decimal("350000")
        self.caisse.save()
        services.mouvement_bancaire(self.acdir, self.compte, "DEBIT", 1500000, AUJ)  # découvert
        titres = [a["titre"] for a in services.alertes()]
        self.assertTrue(any("à découvert" in t for t in titres))
        self.assertTrue(any("au-dessus du plafond" in t for t in titres))
        self.assertEqual(services.alertes()[0]["niveau"], "critique")  # les alertes critiques passent en premier
        self.assertEqual(self.as_(self.resp).get(API + "alertes/").status_code, 200)
        self.assertEqual(self.as_(self.agent).get(API + "alertes/").status_code, 403)


class EtatsTests(TresoBase):
    def test_etat_exports_et_dashboard(self):
        self.mvt("CREDIT", 500000, 2)
        self.mvt("DEBIT", 100000, 1)
        services.mouvement_caisse(self.acdir, self.caisse, "ENTREE", 20000)
        c = self.as_(self.resp)
        du, au = str(AUJ - timedelta(days=5)), str(AUJ)
        e = c.get(f"{API}etat/?du={du}&au={au}").data
        self.assertEqual(Decimal(str(e["total"]["encaissements"])), Decimal("520000"))
        self.assertEqual(Decimal(str(e["total"]["decaissements"])), Decimal("100000"))
        self.assertEqual(Decimal(str(e["total"]["cloture"])), Decimal("1000000") + Decimal("100000") + Decimal("500000") - Decimal("100000") + Decimal("20000"))
        x = c.get(f"{API}etat/?du={du}&au={au}&fmt=xlsx")
        self.assertTrue(x.content.startswith(b"PK"))
        p = c.get(f"{API}etat/?du={du}&au={au}&fmt=pdf")
        self.assertTrue(p.content.startswith(b"%PDF"))
        self.assertEqual(c.get(f"{API}etat/?du={au}&au={du}").status_code, 400)
        self.assertTrue(c.get(API + "mouvements/export/").content.startswith(b"PK"))
        d = c.get(API + "dashboard/").data
        self.assertIn("position", d)
        self.assertEqual(Decimal(str(d["position"]["total"])), Decimal("1520000"))
        self.assertEqual(self.as_(self.agent).get(API + "dashboard/").status_code, 403)
