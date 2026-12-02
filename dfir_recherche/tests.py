import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Direction, Notification, UserProfile
from dfir_formateurs.models import FormateurDFIR
from dfir_socle.models import AffectationFonction, Referentiel
from dfir_socle.services import NOM_DFIR
from workflow import engine

from . import services
from .models import EtapeProjet, ProjetRecherche, PublicationScientifique, RapportRecherche
from .tasks import relancer_etapes
from .views import compute_recherche_kpis

API = "/api/dfir/recherche/gestion/"
MEDIA = tempfile.mkdtemp()


def creer(username, role, direction=None):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": direction})
    u.refresh_from_db()
    return u


def rows(r):
    return r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_dfir_lot1", verbosity=0)
        cls.dfir = Direction.objects.get(nom=NOM_DFIR)
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.charge = creer("charge", "AGENT", cls.dfir)
        cls.uchercheur = creer("chercheur", "AGENT", cls.dfir)
        cls.uformateur = creer("formateur", "AGENT", cls.dfir)
        for u, f in ((cls.chef, "DFIR_CHEF_RECHERCHE"), (cls.charge, "DFIR_CHARGE_ETUDES"), (cls.uchercheur, "DFIR_FORMATEUR"), (cls.uformateur, "DFIR_FORMATEUR")):
            AffectationFonction.objects.create(user=u, fonction=f)
        cls.chercheur = FormateurDFIR.objects.create(user=cls.uchercheur, categorie="EXPERT")
        cls.autre = FormateurDFIR.objects.create(user=cls.uformateur)
        cls.domaine = Referentiel.objects.get(type_referentiel="DOMAINE_RECHERCHE", libelle="Chimie analytique")

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def projet_en_cours(self, **kw):
        p = services.creer_projet({"titre": "Qualité des eaux de forage", "type_projet": "RECHERCHE", "problematique": "Contamination", "objectifs": "Cartographier",
                                   "responsable": self.chercheur, "domaine": self.domaine, **kw}, self.charge)
        services.soumettre_projet(p, self.charge)
        p.refresh_from_db()
        engine.decider(p.instance_validation, self.chef, "APPROUVE")
        engine.decider(p.instance_validation, self.directeur, "APPROUVE")
        p.refresh_from_db()
        return p


class ProjetTests(Base):
    def test_proposition_validation_et_equipe(self):
        c = self.as_(self.charge)
        r = c.post(API + "projets/", {"titre": "Étude des sols", "type_projet": "ETUDE_TECHNIQUE", "objectifs": "Caractériser", "demandeur_direction": self.dfir.pk}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(r.data["reference"].startswith("ET-"))
        pid = r.data["id"]
        r = c.post(API + f"projets/{pid}/soumettre/")
        self.assertEqual(r.status_code, 400)  # responsable et besoin manquants
        c.patch(API + f"projets/{pid}/", {"responsable": self.chercheur.pk, "besoin": "Fondations du nouveau bâtiment"}, format="json")
        self.assertEqual(c.post(API + f"projets/{pid}/soumettre/").data["statut"], "EN_VALIDATION")
        p = ProjetRecherche.objects.get(pk=pid)
        self.assertEqual(p.instance_validation.circuit.code, "DFIR_ETUDE")
        engine.decider(p.instance_validation, self.chef, "REJETE", "Préciser le périmètre")
        p.refresh_from_db()
        self.assertEqual((p.statut, p.motif), ("REJETE", "Préciser le périmètre"))
        c.patch(API + f"projets/{pid}/", {"besoin": "Fondations, 3 sondages"}, format="json")
        c.post(API + f"projets/{pid}/soumettre/")
        p.refresh_from_db()
        engine.decider(p.instance_validation, self.chef, "APPROUVE")
        engine.decider(p.instance_validation, self.directeur, "APPROUVE")
        p.refresh_from_db()
        self.assertEqual(p.statut, "EN_COURS")
        self.assertEqual(c.patch(API + f"projets/{pid}/", {"objectifs": "autre"}, format="json").status_code, 400)
        r = c.post(API + f"projets/{pid}/equipe/", {"intervenant": self.autre.pk, "role": "MEMBRE", "heures_prevues": 40, "date_debut": "2030-01-01", "date_fin": "2030-03-31"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["equipe"][0]["heures_prevues"], Decimal("40"))
        self.assertEqual(c.post(API + f"projets/{pid}/equipe/", {"intervenant": self.autre.pk}, format="json").status_code, 400)

    def test_cloisonnement_et_contribution(self):
        p = self.projet_en_cours()
        # le responsable scientifique (formateur, sans droit sur le module) voit et fait avancer son projet
        c = self.as_(self.uchercheur)
        self.assertEqual([x["id"] for x in rows(c.get(API + "projets/"))], [p.pk])
        self.assertEqual(c.patch(API + f"projets/{p.pk}/", {"resultats": "Nitrates élevés"}, format="json").status_code, 200)
        self.assertEqual(c.patch(API + f"projets/{p.pk}/", {"titre": "X"}, format="json").status_code, 403)
        self.assertEqual(c.get(API + "tableau/").status_code, 403)
        # un autre formateur ne voit rien
        self.assertEqual(rows(self.as_(self.uformateur).get(API + "projets/")), [])


class EtapeTests(Base):
    def test_planning_validation_et_retard(self):
        p = self.projet_en_cours()
        c = self.as_(self.uchercheur)
        hier = timezone.localdate() - timedelta(days=3)
        r = c.post(API + "etapes/", {"projet": p.pk, "ordre": 1, "intitule": "Campagne de prélèvements", "date_fin_prevue": hier.isoformat(), "jalon": True, "livrable": "Échantillons"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        e = EtapeProjet.objects.get(pk=r.data["id"])
        self.assertTrue(r.data["en_retard"])
        self.assertEqual(services.tableau_de_bord()["a_traiter"]["etapes_en_retard"], 1)
        self.assertEqual(relancer_etapes(), 1)
        self.assertTrue(Notification.objects.filter(user=self.uchercheur, message__contains="Campagne").exists())
        c.patch(API + f"etapes/{e.pk}/", {"avancement": 60}, format="json")
        e.refresh_from_db()
        self.assertEqual(e.statut, "EN_COURS")
        self.assertEqual(c.post(API + f"etapes/{e.pk}/soumettre/").data["statut"], "SOUMISE")
        self.assertEqual(c.patch(API + f"etapes/{e.pk}/", {"avancement": 10}, format="json").status_code, 400)
        self.assertEqual(c.post(API + f"etapes/{e.pk}/decider/", {"valider": True}, format="json").status_code, 403)  # pas de droit de validation
        r = self.as_(self.chef).post(API + f"etapes/{e.pk}/decider/", {"valider": False}, format="json")
        self.assertEqual(r.status_code, 400)  # motif requis
        r = self.as_(self.chef).post(API + f"etapes/{e.pk}/decider/", {"valider": False, "commentaire": "Manque 2 sites"}, format="json")
        self.assertEqual(r.data["statut"], "A_REPRENDRE")
        self.as_(self.uchercheur).post(API + f"etapes/{e.pk}/soumettre/")
        r = self.as_(self.chef).post(API + f"etapes/{e.pk}/decider/", {"valider": True}, format="json")
        self.assertEqual(r.data["statut"], "VALIDEE")
        self.assertEqual(services.avancement(p), 100.0)
        self.assertEqual(services.retards().count(), 0)


class RapportTests(Base):
    def test_versions_validation_scientifique_et_cloture(self):
        p = self.projet_en_cours()
        EtapeProjet.objects.create(projet=p, intitule="Analyse", date_fin_prevue=date(2030, 1, 1), statut="VALIDEE", avancement=100)
        c = self.as_(self.uchercheur)
        r = c.post(API + "rapports/", {"projet": p.pk, "titre": "Rapport final", "type_rapport": "FINAL"}, format="json")
        rid = r.data["id"]
        self.assertEqual(c.post(API + f"rapports/{rid}/soumettre/").status_code, 400)  # aucune version
        for n in (1, 2):
            r = c.post(API + f"rapports/{rid}/versions/", {"fichier": SimpleUploadedFile(f"v{n}.pdf", b"%PDF-1.4"), "commentaire": f"v{n}"}, format="multipart")
            self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual([v["numero"] for v in r.data["versions"]], [2, 1])
        self.assertEqual(self.as_(self.chef).post(API + f"projets/{p.pk}/achever/").status_code, 400)  # rapport final non validé
        c = self.as_(self.uchercheur)
        c.post(API + f"rapports/{rid}/soumettre/")
        rap = RapportRecherche.objects.get(pk=rid)
        self.assertEqual(rap.instance_validation.circuit.code, "DFIR_RAPPORT_RECHERCHE")
        self.assertEqual(c.post(API + f"rapports/{rid}/versions/", {"fichier": SimpleUploadedFile("v3.pdf", b"x")}, format="multipart").status_code, 400)
        engine.decider(rap.instance_validation, self.chef, "APPROUVE")
        engine.decider(rap.instance_validation, self.directeur, "APPROUVE")
        rap.refresh_from_db()
        self.assertTrue(rap.valide and rap.statut == "VALIDE")
        self.assertEqual(self.as_(self.chef).post(API + f"projets/{p.pk}/achever/").data["statut"], "ACHEVE")
        # valorisation possible après la clôture
        r = c.post(API + "recommandations/", {"rapport": rid, "description": "Traiter les forages de Bingerville", "destinataire": "Ministère de l'Hydraulique"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(c.patch(API + f"projets/{p.pk}/", {"resultats_exploitables": "Carte de vulnérabilité", "diffusion": "PUBLIQUE"}, format="json").status_code, 200)
        kpi = compute_recherche_kpis()
        self.assertEqual((kpi["nombre_rapports_valides"], kpi["taux_realisation_projets_recherche"]), (1, 100.0))


class PublicationTests(Base):
    def test_cycle_publication_et_kpi(self):
        p = self.projet_en_cours()
        c = self.as_(self.uchercheur)
        r = c.post(API + "publications/", {"projet": p.pk, "titre": "Nitrates dans les eaux souterraines", "type_publication": "ARTICLE"}, format="json")
        self.assertEqual(r.data["statut"], "EN_REDACTION")
        pid = r.data["id"]
        self.assertEqual(c.post(API + f"publications/{pid}/statut/", {"statut": "SOUMISE"}, format="json").data["statut"], "SOUMISE")
        self.assertEqual(compute_recherche_kpis()["nombre_publications"], 0)
        self.assertEqual(c.post(API + f"publications/{pid}/statut/", {"statut": "PUBLIEE"}, format="json").status_code, 400)  # auteurs et revue
        c.patch(API + f"publications/{pid}/", {"auteurs": "Bamba I., Yao J.", "support": "Revue Ivoirienne des Sciences"}, format="json")
        c.post(API + f"publications/{pid}/statut/", {"statut": "ACCEPTEE"}, format="json")
        self.assertEqual(c.post(API + f"publications/{pid}/statut/", {"statut": "SOUMISE"}, format="json").status_code, 400)  # retour arrière
        r = c.post(API + f"publications/{pid}/statut/", {"statut": "PUBLIEE"}, format="json")
        self.assertEqual(r.data["statut"], "PUBLIEE")
        self.assertIsNotNone(PublicationScientifique.objects.get(pk=pid).date_publication)
        self.assertEqual(compute_recherche_kpis()["nombre_publications"], 1)
        self.assertEqual(c.delete(API + f"publications/{pid}/").status_code, 400)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)
