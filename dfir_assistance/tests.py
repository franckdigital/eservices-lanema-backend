import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Direction, UserProfile
from dfir_formateurs import services as isv
from dfir_formateurs.models import FormateurDFIR, Indisponibilite
from dfir_participants.models import ContactEntreprise, EntrepriseDFIR
from dfir_socle.models import AffectationFonction, Referentiel
from dfir_socle.services import NOM_DFIR
from expenses.models import DossierDepense
from referentiels.models import ExerciceBudgetaire
from workflow import engine

from .models import DemandeAssistance, EnqueteSatisfaction, MissionAssistance

API = "/api/dfir/assistance/gestion/"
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
        cls.resp = creer("resp", "CHEF_SERVICE", cls.dfir)
        cls.assistant = creer("assistant", "AGENT", cls.dfir)
        cls.agent = creer("agent", "AGENT", cls.dfir)
        cls.uexpert = creer("expert", "AGENT", cls.dfir)
        cls.uautre = creer("autre", "AGENT", cls.dfir)
        for u, f in ((cls.resp, "DFIR_RESP_ASSISTANCE"), (cls.assistant, "DFIR_AGENT_ADMIN"), (cls.uexpert, "DFIR_EXPERT"), (cls.uautre, "DFIR_FORMATEUR")):
            AffectationFonction.objects.create(user=u, fonction=f)
        cls.expert = FormateurDFIR.objects.create(user=cls.uexpert, categorie="EXPERT")
        cls.autre = FormateurDFIR.objects.create(user=cls.uautre, categorie="EXPERT")
        cls.externe = FormateurDFIR.objects.create(type_intervenant="EXTERNE", nom="Kone", categorie="EXPERT", tarif_horaire=Decimal("20000"))
        cls.ent = EntrepriseDFIR.objects.create(nom="Laboratoire Ivoire Eau", email="contact@ivoire-eau.ci")
        cls.contact = ContactEntreprise.objects.create(entreprise=cls.ent, nom="Mme Diomandé", fonction="Responsable qualité", email="qualite@ivoire-eau.ci", principal=True)
        cls.type = Referentiel.objects.get(type_referentiel="CATEGORIE_PRESTATION", libelle="Accompagnement à l'accréditation")

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def mission_planifiee(self, **kw):
        j = timezone.localdate()
        m = MissionAssistance.objects.create(reference=f"MA-T-{MissionAssistance.objects.count()}", entreprise=self.ent, contact=self.contact, statut="PREPARATION",
                                             objet="Audit à blanc", objectifs="Préparer l'audit COFRAC", lieu="Abidjan, Yopougon",
                                             date_debut_prevue=kw.get("debut", j + timedelta(days=5)), date_fin_prevue=kw.get("fin", j + timedelta(days=6)), chef_mission=self.expert)
        c = self.as_(self.assistant)
        self.assertEqual(c.post(API + f"missions/{m.pk}/experts/", {"intervenant": self.expert.pk, "role": "RESPONSABLE", "heures_prevues": 16}, format="json").status_code, 200)
        self.assertEqual(c.post(API + f"missions/{m.pk}/soumettre-om/").status_code, 200)
        m.refresh_from_db()
        engine.decider(m.instance_om, self.resp, "APPROUVE")
        engine.decider(m.instance_om, self.directeur, "APPROUVE")
        m.refresh_from_db()
        return m


class DemandeTests(Base):
    def test_circuit_demande_et_ouverture_mission(self):
        c = self.as_(self.agent)
        data = {"entreprise": self.ent.pk, "contact": self.contact.pk, "type_prestation": self.type.pk, "objet": "Accompagnement ISO/CEI 17025", "besoin": "Préparer l'accréditation"}
        self.assertEqual(c.post(API + "demandes/", data, format="json").status_code, 403)
        c = self.as_(self.assistant)
        r = c.post(API + "demandes/", data, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        d = DemandeAssistance.objects.get(pk=r.data["id"])
        self.assertTrue(d.numero.startswith("DA-"))
        self.assertEqual(c.post(API + f"demandes/{d.pk}/soumettre/").data["statut"], "EN_VALIDATION")
        c = self.as_(self.resp)
        self.assertEqual(c.patch(API + f"demandes/{d.pk}/", {"objet": "X"}, format="json").status_code, 400)
        self.assertEqual(c.patch(API + f"demandes/{d.pk}/", {"qualification": "Faisable, 3 jours", "expert_propose": self.expert.pk, "faisable": True}, format="json").status_code, 200)
        d.refresh_from_db()
        engine.decider(d.instance_validation, self.resp, "APPROUVE")
        engine.decider(d.instance_validation, self.directeur, "APPROUVE")
        d.refresh_from_db()
        self.assertEqual(d.statut, "VALIDEE")
        r = self.as_(self.assistant).post(API + f"demandes/{d.pk}/ouvrir-mission/", {"date_debut_prevue": "2030-01-10", "date_fin_prevue": "2030-01-12"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        m = MissionAssistance.objects.get(pk=r.data["mission"])
        self.assertEqual((m.statut, m.chef_mission, m.contact), ("PREPARATION", self.expert, self.contact))
        d.refresh_from_db()
        self.assertEqual(d.statut, "MISSION")
        # historique de l'entreprise
        h = self.as_(self.resp).get(API + f"entreprises/{self.ent.pk}/").data["historique"]
        self.assertEqual({x["type"] for x in h}, {"Demande d'assistance", "Mission d'assistance"})


class MissionTests(Base):
    def test_cycle_complet(self):
        j = timezone.localdate()
        m = MissionAssistance.objects.create(reference="MA-T", entreprise=self.ent, contact=self.contact, statut="PREPARATION", objet="Audit à blanc",
                                             date_debut_prevue=j + timedelta(days=5), date_fin_prevue=j + timedelta(days=6))
        c = self.as_(self.assistant)
        # expert indisponible : refus (contrôle du Lot 3)
        Indisponibilite.objects.create(intervenant=self.autre, date_debut=j + timedelta(days=6), date_fin=j + timedelta(days=8))
        r = c.post(API + f"missions/{m.pk}/experts/", {"intervenant": self.autre.pk}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("indisponible", str(r.data))
        c.post(API + f"missions/{m.pk}/experts/", {"intervenant": self.expert.pk, "role": "RESPONSABLE", "heures_prevues": 16}, format="json")
        r = c.post(API + f"missions/{m.pk}/soumettre-om/")
        self.assertEqual(r.status_code, 400)  # objectifs et lieu manquants
        self.assertIn("objectifs", str(r.data))
        c.patch(API + f"missions/{m.pk}/", {"objectifs": "Évaluer la conformité", "lieu": "Yopougon"}, format="json")
        r = c.post(API + f"missions/{m.pk}/soumettre-om/")
        self.assertEqual(r.data["statut"], "OM_VALIDATION")
        self.assertTrue(r.data["numero_om"].startswith("OM-DFIR-"))
        self.assertEqual(c.patch(API + f"missions/{m.pk}/", {"lieu": "Autre"}, format="json").status_code, 400)
        m.refresh_from_db()
        engine.decider(m.instance_om, self.resp, "APPROUVE")
        engine.decider(m.instance_om, self.directeur, "APPROUVE")
        m.refresh_from_db()
        self.assertEqual(m.statut, "PLANIFIEE")
        r = c.get(API + f"missions/{m.pk}/ordre-mission/")
        self.assertTrue(r.content.startswith(b"%PDF"))
        # l'expert de la mission la conduit ; un intervenant sans droit sur le module ne voit pas les missions des autres
        self.assertEqual(rows(self.as_(self.uautre).get(API + "missions/")), [])
        e = self.as_(self.uexpert)
        self.assertEqual([x["id"] for x in rows(e.get(API + "missions/"))], [m.pk])
        self.assertEqual(e.post(API + f"missions/{m.pk}/demarrer/").data["statut"], "EN_COURS")
        self.assertEqual(e.post(API + f"missions/{m.pk}/fin-terrain/").status_code, 400)  # compte rendu requis
        self.assertEqual(e.patch(API + f"missions/{m.pk}/", {"compte_rendu": "Visite des 3 laboratoires."}, format="json").status_code, 200)
        self.assertEqual(e.patch(API + f"missions/{m.pk}/", {"objectifs": "X"}, format="json").status_code, 403)
        self.assertEqual(e.post(API + "diagnostics/", {"mission": m.pk, "date_diagnostic": j.isoformat(), "constats": "Traçabilité incomplète", "recommandations": "Raccorder les étalons"}, format="json").status_code, 201)
        self.assertEqual(e.post(API + "actions/", {"mission": m.pk, "intitule": "Raccorder les thermomètres", "responsable": "Mme Diomandé", "echeance": (j + timedelta(days=60)).isoformat()}, format="json").status_code, 201)
        self.assertEqual(e.post(API + f"missions/{m.pk}/fin-terrain/").data["statut"], "RAPPORT")
        self.assertEqual(e.post(API + f"missions/{m.pk}/soumettre-rapport/").status_code, 400)  # rapport absent
        e.patch(API + f"missions/{m.pk}/", {"synthese_rapport": "Laboratoire prêt à 70 %."}, format="json")
        self.assertEqual(e.post(API + f"missions/{m.pk}/soumettre-rapport/").data["statut"], "RAPPORT_VALIDATION")
        m.refresh_from_db()
        engine.decider(m.instance_rapport, self.directeur, "REJETE", "Chiffrer les écarts")
        m.refresh_from_db()
        self.assertEqual(m.statut, "RAPPORT")
        self.assertIn("Chiffrer les écarts", m.motif)
        e.post(API + f"missions/{m.pk}/soumettre-rapport/")
        m.refresh_from_db()
        engine.decider(m.instance_rapport, self.directeur, "APPROUVE")
        m.refresh_from_db()
        self.assertEqual(m.statut, "TERMINEE")
        self.assertTrue(m.diagnostic_realise and m.plan_amelioration_elabore)
        a = m.experts.get()
        self.assertEqual((a.statut, a.heures_realisees), ("REALISEE", Decimal("16")))
        # plan d'amélioration suivi après clôture ; mission elle-même figée
        act = m.actions.get()
        self.assertEqual(self.as_(self.assistant).patch(API + f"actions/{act.pk}/", {"statut": "REALISEE", "efficacite": "EFFICACE"}, format="json").data["avancement"], 100)
        self.assertEqual(self.as_(self.assistant).patch(API + f"missions/{m.pk}/", {"compte_rendu": "x"}, format="json").status_code, 400)
        # enquête de satisfaction
        self.assertEqual(self.as_(self.assistant).post(API + f"missions/{m.pk}/envoyer-enquete/").status_code, 200)
        self.assertEqual(mail.outbox[-1].to, ["qualite@ivoire-eau.ci"])
        tok = EnqueteSatisfaction.objects.get(mission=m).token
        pub = APIClient()
        self.assertFalse(pub.get(f"/api/dfir/assistance/satisfaction/{tok}/").data["deja_repondu"])
        self.assertEqual(pub.post(f"/api/dfir/assistance/satisfaction/{tok}/", {"note_qualite": 5, "note_delais": 4}, format="json").status_code, 400)
        notes = {"note_qualite": 5, "note_delais": 4, "note_expertise": 5, "note_globale": 4, "recommanderait": True}
        self.assertEqual(pub.post(f"/api/dfir/assistance/satisfaction/{tok}/", notes, format="json").status_code, 200)
        self.assertEqual(pub.post(f"/api/dfir/assistance/satisfaction/{tok}/", notes, format="json").status_code, 400)
        m.refresh_from_db()
        self.assertEqual(m.satisfaction, 4)

    def test_mission_bloque_l_agenda_et_annulation(self):
        m = self.mission_planifiee()
        self.assertEqual(m.statut, "PLANIFIEE")
        conf = isv.conflits_hors_seances(self.expert, m.date_debut_prevue, m.date_debut_prevue)
        self.assertTrue(any(m.reference in x or "Audit" in x for x in conf))
        c = self.as_(self.assistant)
        self.assertEqual(c.post(API + f"missions/{m.pk}/annuler/", {"motif": ""}, format="json").status_code, 400)
        self.assertEqual(c.post(API + f"missions/{m.pk}/annuler/", {"motif": "Report du client"}, format="json").data["statut"], "ANNULEE")
        self.assertEqual(m.experts.get().statut, "ANNULEE")
        self.assertEqual(isv.conflits_hors_seances(self.expert, m.date_debut_prevue, m.date_debut_prevue), [])

    def test_expert_externe_et_vacation(self):
        j = timezone.localdate()
        m = MissionAssistance.objects.create(reference="MA-X", entreprise=self.ent, statut="PREPARATION", objet="Diagnostic", objectifs="o", lieu="l",
                                             date_debut_prevue=j - timedelta(days=10), date_fin_prevue=j - timedelta(days=9))
        self.as_(self.assistant).post(API + f"missions/{m.pk}/experts/", {"intervenant": self.externe.pk, "heures_prevues": 12}, format="json")
        MissionAssistance.objects.filter(pk=m.pk).update(statut="RAPPORT_VALIDATION")
        from .services import cloturer

        cloturer(MissionAssistance.objects.get(pk=m.pk))
        v = isv.preparer_vacation(self.externe, j - timedelta(days=30), j, self.resp)
        self.assertEqual(v.montant, Decimal("240000"))


@override_settings(MEDIA_ROOT=MEDIA)
class FraisTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        call_command("setup_daaf_lot1", verbosity=0)
        j = timezone.localdate()
        ExerciceBudgetaire.objects.get_or_create(code=str(j.year), defaults={"libelle": "Ex", "date_debut": date(j.year, 1, 1), "date_fin": date(j.year, 12, 31),
                                                                            "statut": "OUVERT", "est_courant": True})

    def test_frais_de_mission_vers_daaf(self):
        m = self.mission_planifiee()
        c = self.as_(self.assistant)
        self.assertEqual(c.post(API + f"missions/{m.pk}/frais/", {"montant": 0}, format="json").status_code, 400)
        r = c.post(API + f"missions/{m.pk}/frais/", {"montant": "350000", "detail": "Transport et hébergement 2 jours"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        d = DossierDepense.objects.get(pk=r.data["frais"]["id"])
        self.assertEqual((d.type_depense, d.montant_estime, d.direction), ("MISSION", Decimal("350000"), self.dfir))
        self.assertEqual(d.statut, "EN_VALIDATION")
        self.assertEqual(c.post(API + f"missions/{m.pk}/frais/", {"montant": "1000"}, format="json").status_code, 400)  # déjà demandée

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)
