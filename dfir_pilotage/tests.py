import io
import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from core.models import Direction, Document, UserProfile
from dfir_assistance.models import MissionAssistance
from dfir_formateurs.models import FormateurDFIR
from dfir_participants.models import EntrepriseDFIR
from dfir_socle.models import AffectationFonction
from dfir_socle.services import NOM_DFIR

from . import kpis, rapports, services
from .models import CleApiExterne, ObjectifAnnuel

API = "/api/dfir/pilotage/"
EXT = "/api/dfir/externe/v1/"
MEDIA = tempfile.mkdtemp()


def creer(username, role, direction=None):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": direction})
    u.refresh_from_db()
    return u


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_dfir_lot1", verbosity=0)
        cls.dfir = Direction.objects.get(nom=NOM_DFIR)
        cls.autre = Direction.objects.create(nom="Autre direction")
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.gestionnaire = creer("gestion", "AGENT", cls.dfir)
        cls.uformateur = creer("formateur", "AGENT", cls.dfir)
        cls.etranger = creer("etranger", "AGENT", cls.autre)
        cls.admin = creer("admin", "ADMIN", None)
        for u, f in ((cls.chef, "DFIR_CHEF_FORMATION"), (cls.gestionnaire, "DFIR_GESTIONNAIRE_FIN"), (cls.uformateur, "DFIR_FORMATEUR")):
            AffectationFonction.objects.create(user=u, fonction=f)
        cls.formateur = FormateurDFIR.objects.create(user=cls.uformateur, categorie="FORMATEUR")
        cls.ent = EntrepriseDFIR.objects.create(nom="Ciments du Sud")
        cls.mission = MissionAssistance.objects.create(reference="MA-P1", entreprise=cls.ent, objet="Audit à blanc", statut="TERMINEE")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c


class CatalogueTests(Base):
    def test_catalogue_de_90_indicateurs_en_10_categories(self):
        self.assertGreaterEqual(len(kpis.INDICATEURS), 80)
        self.assertEqual(len(kpis.CATEGORIES), 10)
        codes = [i["code"] for i in kpis.INDICATEURS]
        self.assertEqual(len(codes), len(set(codes)))  # codes uniques
        for cat, _ in kpis.CATEGORIES:
            self.assertGreaterEqual(sum(1 for i in kpis.INDICATEURS if i["categorie"] == cat), 6, cat)
        self.assertTrue(all(i["sens"] in ("haut", "bas") and i["unite"] in kpis.UNITES for i in kpis.INDICATEURS))

    def test_calcul_complet_sans_donnees_ni_erreur(self):
        r = kpis.calculer(2026)
        self.assertEqual(len(r["indicateurs"]), len(kpis.INDICATEURS))
        self.assertTrue(all(i["valeur"] is None or isinstance(i["valeur"], float) for i in r["indicateurs"]))
        self.assertEqual({i["code"]: i["valeur"] for i in r["indicateurs"]}["documents_dfir"], 0)

    def test_un_module_en_erreur_ne_bloque_pas_les_autres(self):
        with mock.patch("dfir_formations.views.compute_formations_kpis", side_effect=RuntimeError("module indisponible")):
            r = {i["code"]: i["valeur"] for i in kpis.calculer(2026)["indicateurs"]}
        self.assertIsNone(r["nombre_sessions_realisees"])
        self.assertIsNotNone(r["nombre_missions"])

    def test_valeurs_reelles_et_periode(self):
        EntrepriseDFIR.objects.create(nom="Autre")
        MissionAssistance.objects.create(reference="MA-P2", entreprise=self.ent, statut="EN_COURS")
        total = {i["code"]: i["valeur"] for i in kpis.calculer(timezone.localdate().year)["indicateurs"]}
        self.assertEqual(total["missions_actives"], 1)  # seule la mission en cours (la terminée n'est plus « active »)
        passe = {i["code"]: i["valeur"] for i in kpis.calculer(annee=1999, debut=date(1999, 1, 1), fin=date(1999, 12, 31))["indicateurs"]}
        self.assertEqual(passe["nombre_missions"], 0)


class ProfilsTests(Base):
    def test_profils_par_fonction(self):
        self.assertIn("directeur", services.profils_de(self.directeur))
        self.assertEqual(services.profils_de(self.chef), ["chef_formation"])
        self.assertEqual(services.profils_de(self.gestionnaire), ["gestionnaire_financier"])
        self.assertEqual(services.profils_de(self.uformateur), ["formateur"])
        self.assertEqual(services.profils_de(self.etranger), [])
        self.assertEqual(services.profils_de(self.admin)[0], "dg")  # accès complet (Direction générale, admin)

    def test_tableau_limite_aux_categories_du_profil(self):
        c = self.as_(self.gestionnaire)
        t = c.get(API + "tableau/").data
        self.assertEqual(t["profil"], "gestionnaire_financier")
        self.assertEqual({i["categorie"] for i in t["indicateurs"]}, {"FINANCES"})
        self.assertEqual(self.as_(self.gestionnaire).get(API + "tableau/?profil=directeur").status_code, 403)
        self.assertEqual(self.as_(self.etranger).get(API + "tableau/").status_code, 403)
        t = self.as_(self.directeur).get(API + "tableau/?profil=directeur").data
        self.assertEqual(len(t["categories"]), 10)
        self.assertEqual(self.as_(self.chef).get(API + "tableau/?profil=inconnu").status_code, 400)

    def test_tableau_du_formateur_est_personnel(self):
        t = self.as_(self.uformateur).get(API + "tableau/").data
        self.assertEqual((t["profil"], t["formateur"]), ("formateur", self.formateur.nom_complet))
        self.assertIn("heures_realisees", {i["code"] for i in t["indicateurs"]})
        self.assertEqual(self.as_(self.uformateur).get(API + "indicateurs/").data["total"], 0)  # pas d'accès au catalogue complet

    def test_indicateurs_filtres_par_droits(self):
        r = self.as_(self.chef).get(API + "indicateurs/?annee=2026").data
        self.assertEqual({i["categorie"] for i in r["indicateurs"]}, {"FORMATIONS", "PARTICIPANTS", "RESSOURCES", "INTERVENANTS", "QUALITE"})
        tout = self.as_(self.admin).get(API + "indicateurs/?annee=2026").data
        self.assertEqual(tout["total"], len(kpis.INDICATEURS))
        self.assertEqual(self.as_(self.admin).get(API + "indicateurs/?debut=oups&fin=2026-12-31").status_code, 400)
        self.assertEqual(self.as_(self.admin).get(API + "indicateurs/?categorie=FINANCES&annee=2026").data["total"], 8)


class ObjectifsTests(Base):
    def obj(self, code, cible):
        return ObjectifAnnuel(annee=2026, indicateur=code, cible=Decimal(cible))

    def test_evaluation_cumulative_au_prorata(self):
        mi_annee = date(2026, 7, 2)  # ~50 % de l'année
        o = self.obj("nombre_sessions_realisees", 10)
        self.assertEqual(services.evaluer(o, 4, 2026, mi_annee)["statut"], "A_RISQUE")  # 4 < 90 % de 5
        self.assertEqual(services.evaluer(o, 5, 2026, mi_annee)["statut"], "EN_BONNE_VOIE")
        self.assertEqual(services.evaluer(o, 10, 2026, mi_annee)["statut"], "ATTEINT")
        self.assertAlmostEqual(float(services.evaluer(o, 4, 2026, mi_annee)["attendu"]), 5.0, delta=0.1)
        self.assertEqual(services.evaluer(o, None, 2026, mi_annee)["statut"], "NON_CALCULE")

    def test_evaluation_d_un_taux_et_des_annees_passee_et_future(self):
        o = self.obj("taux_assiduite", 80)
        j = date(2026, 3, 1)
        self.assertEqual(services.evaluer(o, 70, 2026, j)["statut"], "A_RISQUE")
        self.assertEqual(services.evaluer(o, 75, 2026, j)["statut"], "EN_BONNE_VOIE")
        self.assertEqual(services.evaluer(o, 80, 2026, j)["statut"], "ATTEINT")
        self.assertEqual(services.evaluer(o, 79, 2026, date(2027, 2, 1))["statut"], "NON_ATTEINT")  # année terminée
        self.assertEqual(services.evaluer(o, 90, 2026, date(2025, 6, 1))["statut"], "A_VENIR")

    def test_evaluation_d_un_indicateur_a_minimiser(self):
        o = self.obj("nombre_reclamations", 10)
        mi = date(2026, 7, 2)
        self.assertEqual(services.evaluer(o, 3, 2026, mi)["statut"], "EN_BONNE_VOIE")
        self.assertEqual(services.evaluer(o, 8, 2026, mi)["statut"], "A_RISQUE")
        self.assertEqual(services.evaluer(o, 9, 2026, date(2027, 1, 5))["statut"], "ATTEINT")
        self.assertEqual(services.evaluer(o, 12, 2026, date(2027, 1, 5))["statut"], "NON_ATTEINT")

    def test_definition_par_le_directeur_seulement(self):
        corps = {"annee": 2026, "indicateur": "nombre_sessions_realisees", "cible": 12, "commentaire": "Plan 2026"}
        self.assertEqual(self.as_(self.chef).post(API + "objectifs/", corps, format="json").status_code, 403)
        self.assertEqual(self.as_(self.directeur).post(API + "objectifs/", corps, format="json").status_code, 201)
        corps["cible"] = 14
        self.assertEqual(self.as_(self.directeur).post(API + "objectifs/", corps, format="json").status_code, 201)  # mise à jour, pas de doublon
        self.assertEqual(ObjectifAnnuel.objects.count(), 1)
        self.assertEqual(ObjectifAnnuel.objects.get().cible, Decimal("14"))
        for mauvais in ({"indicateur": "inconnu"}, {"cible": 0}, {"cible": "abc"}, {"annee": 1900}):
            self.assertEqual(self.as_(self.directeur).post(API + "objectifs/", {**corps, **mauvais}, format="json").status_code, 400, mauvais)

    def test_suivi_filtre_par_droits_et_suppression(self):
        services.definir_objectif(self.directeur, 2026, "nombre_sessions_realisees", 12)
        services.definir_objectif(self.directeur, 2026, "taux_recouvrement", 90)
        r = self.as_(self.gestionnaire).get(API + "objectifs/?annee=2026").data["objectifs"]
        self.assertEqual([o["indicateur"] for o in r], ["taux_recouvrement"])  # le gestionnaire ne voit que les finances
        self.assertEqual(len(self.as_(self.directeur).get(API + "objectifs/?annee=2026").data["objectifs"]), 2)
        oid = ObjectifAnnuel.objects.first().pk
        self.assertEqual(self.as_(self.chef).delete(f"{API}objectifs/{oid}/").status_code, 403)
        self.assertEqual(self.as_(self.directeur).delete(f"{API}objectifs/{oid}/").status_code, 204)


class PeriodesEtRapportsTests(Base):
    def test_periodes(self):
        self.assertEqual(services.periode("mensuel", 2026, 2)[:2], (date(2026, 2, 1), date(2026, 2, 28)))
        self.assertEqual(services.periode("trimestriel", 2026, 4)[:2], (date(2026, 10, 1), date(2026, 12, 31)))
        self.assertEqual(services.periode("semestriel", 2026, 1)[:2], (date(2026, 1, 1), date(2026, 6, 30)))
        self.assertEqual(services.periode("annuel", 2026)[2], "Année 2026")
        self.assertEqual(services.periode("mensuel", 2024, 2)[1], date(2024, 2, 29))
        for p, n in (("mensuel", 13), ("trimestriel", 5), ("semestriel", 3), ("hebdomadaire", 1)):
            with self.assertRaises(ValidationError):
                services.periode(p, 2026, n)

    def telecharger(self, u, **p):
        return self.as_(u).get(API + "rapports/telecharger/", {"periodicite": "annuel", "annee": timezone.localdate().year, **p})

    def test_rapport_pdf_et_excel(self):
        services.definir_objectif(self.directeur, timezone.localdate().year, "nombre_missions", 5)
        r = self.telecharger(self.directeur, portee="direction")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        self.assertTrue(r.content.startswith(b"%PDF"))
        r = self.telecharger(self.directeur, fmt="xlsx")
        self.assertEqual(r.status_code, 200)
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb.sheetnames[:2], ["Synthèse", "Objectifs"])
        feuille = wb["Synthèse"]
        self.assertEqual(sum(1 for row in feuille.iter_rows(min_row=6) if row[1].value), len(kpis.INDICATEURS))
        self.assertEqual(self.telecharger(self.directeur, fmt="docx").status_code, 400)

    def test_portees_et_droits(self):
        self.assertEqual(self.telecharger(self.chef, portee="service", cible="Service Formation").status_code, 200)
        self.assertEqual(self.telecharger(self.chef, portee="service", cible="Service Recherche et Innovation").status_code, 403)
        self.assertEqual(self.telecharger(self.chef, portee="activite", cible="FINANCES").status_code, 403)
        self.assertEqual(self.telecharger(self.gestionnaire, portee="activite", cible="FINANCES").status_code, 200)
        self.assertEqual(self.telecharger(self.chef, portee="direction").status_code, 403)  # un chef ne couvre pas toute la direction
        self.assertEqual(self.telecharger(self.etranger).status_code, 403)
        self.assertEqual(self.telecharger(self.directeur, portee="service", cible="Inconnu").status_code, 400)
        self.assertEqual(self.telecharger(self.directeur, portee="projet", cible="n'importe quoi").status_code, 400)

    def test_rapport_de_projet(self):
        r = self.telecharger(self.gestionnaire, portee="projet", cible=f"mission:{self.mission.pk}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.telecharger(self.chef, portee="projet", cible=f"mission:{self.mission.pk}").status_code, 403)  # fiche financière
        contenu = rapports.construire(self.admin, "annuel", 2026, 1, "projet", f"mission:{self.mission.pk}")
        self.assertEqual(contenu["projet"]["type"], "Mission d'assistance")
        self.assertEqual(contenu["indicateurs"], [])

    def test_archivage_dans_la_ged(self):
        corps = {"periodicite": "trimestriel", "annee": 2026, "periode": 1, "portee": "service", "cible": "Service Formation"}
        r = self.as_(self.directeur).post(API + "rapports/archiver/", corps, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        d = Document.objects.get(pk=r.data["document"])
        self.assertEqual((d.categorie.nom, d.categorie.parent.nom), ("Rapports d'activité", "Pilotage"))
        self.assertTrue(d.fichier.read().startswith(b"%PDF"))
        again = self.as_(self.directeur).post(API + "rapports/archiver/", corps, format="json")
        self.assertEqual(Document.objects.filter(categorie=d.categorie).count(), 1)  # le même rapport : pas de doublon
        self.assertEqual(again.status_code, 201)
        self.assertEqual(self.as_(self.chef).post(API + "rapports/archiver/", {**corps, "cible": "Service Recherche et Innovation"}, format="json").status_code, 403)


class ExterneTests(Base):
    def cle(self, scopes=("sessions",), **kw):
        return CleApiExterne.generer("SIRH", scopes, self.directeur, **kw)

    def test_gestion_des_cles_par_le_directeur(self):
        corps = {"nom": "SIRH du LANEMA", "scopes": ["sessions", "intervenants"]}
        self.assertEqual(self.as_(self.chef).post(API + "cles/", corps, format="json").status_code, 403)
        r = self.as_(self.directeur).post(API + "cles/", corps, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        cle = r.data["cle"]
        self.assertTrue(cle.startswith("dfir_"))
        self.assertFalse(CleApiExterne.objects.filter(empreinte=cle).exists())  # seule l'empreinte est conservée
        self.assertNotIn("cle", self.as_(self.directeur).get(API + "cles/").data[0])
        self.assertEqual(self.as_(self.directeur).post(API + "cles/", {"nom": "x", "scopes": ["tout"]}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.directeur).post(API + "cles/", {"nom": "", "scopes": ["sessions"]}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.directeur).post(f"{API}cles/{r.data['id']}/revoquer/").status_code, 200)
        self.assertEqual(APIClient().get(EXT + "sessions/", HTTP_X_API_KEY=cle).status_code, 401)

    def test_authentification_et_perimetres(self):
        obj, cle = self.cle()
        c = APIClient()
        self.assertEqual(c.get(EXT + "sessions/").status_code, 401)
        self.assertEqual(c.get(EXT + "sessions/", HTTP_X_API_KEY="dfir_faux").status_code, 401)
        r = c.get(EXT + "sessions/?annee=2026", HTTP_X_API_KEY=cle)
        self.assertEqual((r.status_code, r.data), (200, []))
        self.assertEqual(c.get(EXT + "sessions/", HTTP_AUTHORIZATION=f"Api-Key {cle}").status_code, 200)
        self.assertEqual(c.get(EXT + "missions/", HTTP_X_API_KEY=cle).status_code, 403)  # hors périmètre
        self.assertEqual(c.post(EXT + "sessions/", {}, HTTP_X_API_KEY=cle).status_code, 405)  # lecture seule
        obj.refresh_from_db()
        self.assertEqual(obj.nombre_appels, 3)  # appels authentifiés dans le périmètre, y compris la tentative refusée en 405
        self.assertIsNotNone(obj.derniere_utilisation)

    def test_cle_expiree_et_ressources(self):
        _, cle = self.cle(("missions", "intervenants", "indicateurs"), expire_le=timezone.localdate() - timedelta(days=1))
        self.assertEqual(APIClient().get(EXT + "missions/", HTTP_X_API_KEY=cle).status_code, 401)
        _, cle = self.cle(("missions", "intervenants", "indicateurs"))
        c = APIClient()
        m = c.get(EXT + f"missions/?annee={timezone.localdate().year}", HTTP_X_API_KEY=cle).data
        self.assertEqual(m[0]["reference"], "MA-P1")
        self.assertNotIn("montant", str(m))
        i = c.get(EXT + "intervenants/", HTTP_X_API_KEY=cle).data
        self.assertEqual(i[0]["nom"], self.formateur.nom_complet)
        self.assertNotIn("email", i[0])
        self.assertNotIn("tarif", str(i))  # aucune donnée financière ni personnelle
        ind = c.get(EXT + "indicateurs/?categorie=ASSISTANCE", HTTP_X_API_KEY=cle).data["indicateurs"]
        self.assertEqual({x["categorie"] for x in ind}, {"ASSISTANCE"})
        self.assertEqual(c.get(EXT + "", HTTP_X_API_KEY=cle).data["ressources"], ["indicateurs/", "missions/", "intervenants/"])

    def test_documentation_openapi_publique(self):
        r = APIClient().get(EXT + "openapi.json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["openapi"], "3.0.3")
        self.assertIn("/sessions/", r.data["paths"])
        self.assertEqual(r.data["components"]["securitySchemes"]["ApiKeyAuth"]["name"], "X-API-Key")
