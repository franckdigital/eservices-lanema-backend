import shutil
import tempfile
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Direction, Notification, UserProfile
from dfir_recherche.views import compute_recherche_kpis
from dfir_socle.models import AffectationFonction, Referentiel
from dfir_socle.services import NOM_DFIR
from workflow import engine

from . import services
from .models import ConventionPartenariat, EngagementConvention, Partenaire
from .tasks import alerter_echeances

API = "/api/dfir/partenariats/"
MEDIA = tempfile.mkdtemp()


def creer(username, role, direction=None, **kw):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": direction, **kw})
    u.refresh_from_db()
    return u


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_dfir_lot1", verbosity=0)
        cls.dfir = Direction.objects.get(nom=NOM_DFIR)
        cls.dg_dir = Direction.objects.create(nom="Direction Générale test", type_direction="direction_generale")
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        cls.dg = creer("dg", "DIRECTEUR", None, direction_generale=cls.dg_dir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.assistant = creer("assistant", "AGENT", cls.dfir)
        cls.agent = creer("agent", "AGENT", cls.dfir)
        AffectationFonction.objects.create(user=cls.chef, fonction="DFIR_CHEF_RECHERCHE")
        AffectationFonction.objects.create(user=cls.assistant, fonction="DFIR_AGENT_ADMIN")
        cls.universite = Partenaire.objects.create(nom="Université Félix Houphouët-Boigny", sigle="UFHB",
                                                   categorie=Referentiel.objects.get(type_referentiel="CATEGORIE_PARTENAIRE", libelle="Université"))

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def convention_en_vigueur(self, **kw):
        j = timezone.localdate()
        c = services.creer_convention({"partenaire": self.universite, "objet": "Coopération scientifique", "date_effet": j - timedelta(days=300),
                                       "date_echeance": kw.pop("echeance", j + timedelta(days=400)), **kw}, self.assistant)
        EngagementConvention.objects.create(convention=c, partie="LANEMA", description="Accueillir 2 stagiaires par an")
        services.soumettre(c, self.assistant)
        c.refresh_from_db()
        engine.decider(c.instance_validation, self.directeur, "APPROUVE")
        engine.decider(c.instance_validation, self.dg, "APPROUVE")
        c.refresh_from_db()
        services.enregistrer_signature(c, j - timedelta(days=290), SimpleUploadedFile("conv.pdf", b"%PDF-1.4"))
        return c


class ConventionTests(Base):
    def test_cycle_validation_signature(self):
        c = self.as_(self.assistant)
        r = c.post(API + "partenaires/", {"nom": "Laboratoire National d'Essais du Burkina", "categorie": Referentiel.objects.get(type_referentiel="DOMAINE_RECHERCHE", libelle="Métrologie").pk}, format="json")
        self.assertEqual(r.status_code, 400)  # catégorie hors référentiel
        r = c.post(API + "conventions/", {"partenaire": self.universite.pk, "type_convention": "CADRE", "objet": "Stages et thèses"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        cid = r.data["id"]
        self.assertTrue(r.data["numero"].startswith("CONV-DFIR-"))
        self.assertEqual(c.post(API + f"conventions/{cid}/soumettre/").status_code, 400)  # date d'effet et engagements
        c.patch(API + f"conventions/{cid}/", {"date_effet": "2027-01-01", "date_echeance": "2031-12-31"}, format="json")
        c.post(API + "engagements/", {"convention": cid, "partie": "PARTENAIRE", "description": "Co-encadrer les thèses"}, format="json")
        r = c.post(API + f"conventions/{cid}/soumettre/")
        self.assertEqual(r.data["statut"], "EN_VALIDATION")
        self.assertEqual(c.patch(API + f"conventions/{cid}/", {"objet": "X"}, format="json").status_code, 400)
        self.assertEqual(c.post(API + "engagements/", {"convention": cid, "description": "Autre"}, format="json").status_code, 400)
        conv = ConventionPartenariat.objects.get(pk=cid)
        engine.decider(conv.instance_validation, self.directeur, "APPROUVE")
        conv.refresh_from_db()
        self.assertEqual(conv.statut, "EN_VALIDATION")  # le Directeur général doit encore valider
        engine.decider(conv.instance_validation, self.dg, "APPROUVE")
        conv.refresh_from_db()
        self.assertEqual(conv.statut, "A_SIGNER")
        self.assertEqual(c.post(API + f"conventions/{cid}/signer/", {"date_signature": timezone.localdate().isoformat()}, format="multipart").status_code, 400)  # document signé
        r = c.post(API + f"conventions/{cid}/signer/", {"date_signature": timezone.localdate().isoformat(), "document": SimpleUploadedFile("signee.pdf", b"%PDF-1.4"),
                                                        "signataire_partenaire": "Pr Kouassi, Président"}, format="multipart")
        self.assertEqual(r.data["statut"], "EN_VIGUEUR")
        self.assertEqual(r.data["signataire_partenaire"], "Pr Kouassi, Président")
        self.assertEqual(self.as_(self.agent).get(API + "conventions/").status_code, 403)

    def test_echeance_preavis_expiration_et_renouvellement(self):
        j = timezone.localdate()
        c = self.convention_en_vigueur(echeance=j + timedelta(days=60), preavis_jours=90)
        s = services.situation(c)
        self.assertEqual(s["niveau"], "avertissement")
        self.assertIn("Préavis", s["message"])
        r = alerter_echeances()
        self.assertEqual(r["notifications"], 1)
        self.assertTrue(Notification.objects.filter(user=self.directeur, message__contains=c.numero).exists())
        self.assertEqual(alerter_echeances()["notifications"], 0)  # pas de relance avant 7 jours
        # renouvellement : nouvelle convention liée, engagements repris ; à la signature, l'ancienne est marquée renouvelée
        r = self.as_(self.assistant).post(API + f"conventions/{c.pk}/renouveler/")
        n = ConventionPartenariat.objects.get(pk=r.data["id"])
        self.assertEqual((n.convention_precedente, n.date_effet, n.engagements.count()), (c, c.date_echeance + timedelta(days=1), 1))
        self.assertEqual(self.as_(self.assistant).post(API + f"conventions/{c.pk}/renouveler/").status_code, 400)
        services.soumettre(n, self.assistant)
        n.refresh_from_db()
        engine.decider(n.instance_validation, self.directeur, "APPROUVE")
        engine.decider(n.instance_validation, self.dg, "APPROUVE")
        n.refresh_from_db()
        services.enregistrer_signature(n, j, SimpleUploadedFile("n.pdf", b"%PDF"))
        c.refresh_from_db()
        self.assertEqual(c.statut, "RENOUVELEE")

    def test_expiration_reconduction_et_resiliation(self):
        j = timezone.localdate()
        c1 = self.convention_en_vigueur(echeance=j - timedelta(days=1))
        c2 = self.convention_en_vigueur(echeance=j - timedelta(days=200), reconduction_tacite=True)
        self.assertEqual(services.constater_expirations(), 1)
        c1.refresh_from_db(); c2.refresh_from_db()
        self.assertEqual((c1.statut, c2.statut), ("EXPIREE", "EN_VIGUEUR"))
        self.assertGreaterEqual(services.echeance_effective(c2), j)  # reconduite d'année en année
        self.assertEqual(self.as_(self.assistant).post(API + f"conventions/{c2.pk}/resilier/", {"motif": "x"}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.directeur).post(API + f"conventions/{c2.pk}/resilier/", {"motif": ""}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.directeur).post(API + f"conventions/{c2.pk}/resilier/", {"motif": "Partenariat inactif"}, format="json").data["statut"], "RESILIEE")


class CollaborationTests(Base):
    def test_collaborations_engagements_evaluation_impact(self):
        c = self.convention_en_vigueur()
        api = self.as_(self.assistant)
        autre = Partenaire.objects.create(nom="Centre Suisse de Recherches Scientifiques")
        r = api.post(API + "collaborations/", {"partenaires": [autre.pk], "convention": c.pk, "type_collaboration": "ATELIER", "intitule": "Atelier qualité de l'eau",
                                               "date_debut": "2026-06-10"}, format="json")
        self.assertEqual(r.status_code, 400)  # convention d'un autre partenaire
        r = api.post(API + "collaborations/", {"partenaires": [self.universite.pk, autre.pk], "convention": c.pk, "type_collaboration": "ATELIER", "intitule": "Atelier qualité de l'eau",
                                               "date_debut": "2026-06-10", "statut": "REALISEE", "resultats": "45 participants"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        avant = compute_recherche_kpis()["nombre_collaborations"]
        self.assertEqual(avant, 1)
        e = c.engagements.first()
        api.patch(API + f"engagements/{e.pk}/", {"statut": "TENU"}, format="json")
        self.assertEqual(api.patch(API + f"engagements/{e.pk}/", {"description": "Autre"}, format="json").status_code, 400)
        notes = {"partenaire": self.universite.pk, "annee": 2026, "respect_engagements": 5, "qualite_collaboration": 4, "apports": 4, "visibilite": 3, "recommandation": "RENFORCER"}
        self.assertEqual(self.as_(self.chef).post(API + "evaluations/", notes, format="json").status_code, 403)  # validation (directeur) requise
        self.assertEqual(self.as_(self.directeur).post(API + "evaluations/", {**notes, "apports": 0}, format="json").status_code, 400)
        self.assertEqual(self.as_(self.directeur).post(API + "evaluations/", notes, format="json").status_code, 201)
        self.assertEqual(self.as_(self.directeur).post(API + "evaluations/", notes, format="json").status_code, 400)  # une par an et par évaluateur
        imp = self.as_(self.chef).get(API + f"partenaires/{self.universite.pk}/").data["impact"]
        self.assertEqual((imp["conventions_en_vigueur"], imp["collaborations_realisees"], imp["taux_engagements_tenus"], imp["score_moyen"]), (1, 1, 100.0, 4.0))
        self.assertEqual(imp["derniere_recommandation"], "Renforcer")
        t = self.as_(self.chef).get(API + "tableau/").data
        self.assertEqual((t["partenaires_actifs"], t["conventions"]["EN_VIGUEUR"]), (2, 1))

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)
