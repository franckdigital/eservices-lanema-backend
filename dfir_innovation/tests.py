from datetime import date

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from core.models import Direction, Notification, UserProfile
from dfir_formateurs.models import FormateurDFIR
from dfir_socle.models import AffectationFonction, Referentiel
from dfir_socle.services import NOM_DFIR
from workflow import engine

from . import services
from .models import IdeeInnovation, MethodeProcede, ProjetInnovation, Prototype
from .views import compute_innovation_kpis

API = "/api/dfir/innovation/gestion/"


def creer(username, role, direction=None):
    u = User.objects.create_user(username, f"{username}@test.ci", "x", first_name=username.capitalize())
    UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": direction})
    u.refresh_from_db()
    return u


def rows(r):
    return r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_dfir_lot1", verbosity=0)
        cls.dfir = Direction.objects.get(nom=NOM_DFIR)
        cls.autre_dir = Direction.objects.create(nom="Direction des Essais")
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.charge = creer("charge", "AGENT", cls.dfir)
        cls.agent_essais = creer("technicien", "AGENT", cls.autre_dir)  # agent d'une autre direction : boîte à idées
        cls.umembre = creer("membre", "AGENT", cls.dfir)
        for u, f in ((cls.chef, "DFIR_CHEF_RECHERCHE"), (cls.charge, "DFIR_CHARGE_ETUDES"), (cls.umembre, "DFIR_FORMATEUR")):
            AffectationFonction.objects.create(user=u, fonction=f)
        cls.membre = FormateurDFIR.objects.create(user=cls.umembre)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def idee_retenue(self):
        r = self.as_(self.agent_essais).post(API + "idees/", {"titre": "Étuve connectée", "probleme": "Relevés manuels de température", "description": "Capteurs et alertes SMS"}, format="json")
        i = IdeeInnovation.objects.get(pk=r.data["id"])
        engine.decider(i.instance_validation, self.chef, "APPROUVE")
        i.refresh_from_db()
        return i


class IdeeTests(Base):
    def test_depot_ouvert_evaluation_decision(self):
        c = self.as_(self.agent_essais)
        r = c.post(API + "idees/", {"titre": "Étuve connectée", "probleme": "Relevés manuels", "description": "Capteurs et alertes"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data["statut"], "EN_EVALUATION")
        i = IdeeInnovation.objects.get(pk=r.data["id"])
        self.assertEqual(i.instance_validation.circuit.code, "DFIR_IDEE")
        # l'auteur voit son idée, sans les évaluations ; il ne s'évalue pas
        self.assertEqual(len(rows(c.get(API + "idees/"))), 1)
        self.assertNotIn("evaluations", c.get(API + f"idees/{i.pk}/").data)
        self.assertEqual(c.post(API + f"idees/{i.pk}/evaluer/", {}, format="json").status_code, 403)
        # un autre agent ne voit pas l'idée
        self.assertEqual(rows(self.as_(creer("x", "AGENT", self.autre_dir)).get(API + "idees/")), [])
        notes = {"pertinence": 5, "faisabilite": 4, "impact": 5, "cout": 3, "originalite": 4, "avis": "RETENIR"}
        self.assertEqual(self.as_(self.charge).post(API + f"idees/{i.pk}/evaluer/", {**notes, "cout": 9}, format="json").status_code, 400)
        r = self.as_(self.charge).post(API + f"idees/{i.pk}/evaluer/", notes, format="json")
        self.assertEqual(r.data["score"], 4.2)
        engine.decider(i.instance_validation, self.chef, "REJETE", "Déjà prévu par la DMCT")
        i.refresh_from_db()
        self.assertEqual((i.statut, i.motif), ("REJETEE", "Déjà prévu par la DMCT"))
        self.assertTrue(Notification.objects.filter(user=self.agent_essais, message__contains="non retenue").exists())

    def test_idee_retenue_devient_projet(self):
        i = self.idee_retenue()
        self.assertEqual(i.statut, "RETENUE")
        r = self.as_(self.charge).post(API + f"idees/{i.pk}/lancer-projet/", {"responsable": self.membre.pk, "budget_previsionnel": "2500000"}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        p = ProjetInnovation.objects.get(pk=r.data["projet"])
        self.assertEqual((p.idee, p.responsable, p.statut), (i, self.membre, "EN_COURS"))
        i.refresh_from_db()
        self.assertEqual(i.statut, "PROJET")
        self.assertEqual(self.as_(self.charge).post(API + f"idees/{i.pk}/lancer-projet/", {}, format="json").status_code, 400)


class ProjetTests(Base):
    def test_prototypes_methodes_mise_en_oeuvre_et_kpi(self):
        p = services.lancer_projet(self.idee_retenue(), {"responsable": self.membre}, self.charge)
        e = self.as_(self.umembre)  # responsable du projet (formateur sans droit sur le module)
        self.assertEqual([x["id"] for x in rows(e.get(API + "projets/"))], [p.pk])
        r = e.post(API + "prototypes/", {"projet": p.pk, "nom": "Boîtier capteur", "description": "Arduino + sonde PT100"}, format="json")
        self.assertEqual((r.status_code, r.data["version"]), (201, 1))
        pid = r.data["id"]
        self.assertEqual(self.as_(self.chef).post(API + f"prototypes/{pid}/valider/").status_code, 400)  # aucun test
        e = self.as_(self.umembre)
        e.post(API + f"prototypes/{pid}/tests/", {"date_test": "2026-10-01", "protocole": "Comparaison à un thermomètre étalon", "resultats": "Écart 0,8 °C", "conforme": False}, format="json")
        self.assertEqual(self.as_(self.chef).post(API + f"prototypes/{pid}/valider/").status_code, 400)  # dernier test non conforme
        r = self.as_(self.umembre).post(API + "prototypes/", {"projet": p.pk, "nom": "Boîtier capteur", "modifications": "Sonde recalibrée"}, format="json")
        self.assertEqual(r.data["version"], 2)
        v2 = r.data["id"]
        self.as_(self.umembre).post(API + f"prototypes/{v2}/tests/", {"date_test": "2026-10-15", "protocole": "Idem", "resultats": "Écart 0,1 °C", "conforme": True}, format="json")
        self.assertEqual(self.as_(self.umembre).post(API + f"prototypes/{v2}/valider/").status_code, 403)  # validation : niveau 3
        self.assertEqual(self.as_(self.chef).post(API + f"prototypes/{v2}/valider/").data["statut"], "VALIDE")
        # méthode versionnée
        e = self.as_(self.umembre)
        r = e.post(API + "methodes/", {"projet": p.pk, "code": "met-01", "titre": "Surveillance connectée des étuves", "contenu": "Principe, mode opératoire et critères d'alerte détaillés."}, format="json")
        mid = r.data["id"]
        self.assertEqual(r.data["code"], "MET-01")
        e.post(API + f"methodes/{mid}/soumettre/")
        self.assertEqual(self.as_(self.chef).post(API + f"methodes/{mid}/decider/", {"valider": True}, format="json").data["statut"], "VALIDEE")
        r = self.as_(self.umembre).post(API + f"methodes/{mid}/reviser/")
        self.assertEqual((r.data["version"], r.data["statut"]), (2, "BROUILLON"))
        m2 = r.data["id"]
        self.as_(self.umembre).post(API + f"methodes/{m2}/soumettre/")
        self.as_(self.chef).post(API + f"methodes/{m2}/decider/", {"valider": True}, format="json")
        self.assertEqual(MethodeProcede.objects.get(pk=mid).statut, "REMPLACEE")
        self.assertEqual(self.as_(self.chef).post(API + "methodes/", {"code": "MET-01", "titre": "x", "contenu": "y" * 30}, format="json").status_code, 400)
        # mise en œuvre et clôture
        self.assertEqual(self.as_(self.chef).post(API + f"projets/{p.pk}/mettre-en-oeuvre/", {}, format="json").status_code, 400)
        self.as_(self.chef).post(API + f"projets/{p.pk}/mettre-en-oeuvre/", {"mise_en_oeuvre": "Étuves du laboratoire de microbiologie"}, format="json")
        self.assertEqual(self.as_(self.chef).post(API + f"projets/{p.pk}/cloturer/").data["statut"], "ACHEVE")
        k = compute_innovation_kpis()
        self.assertEqual((k["nombre_prototypes_realises"], k["nombre_nouvelles_methodes"], k["nombre_innovations_mises_en_oeuvre"], k["nombre_projets_acheves"]), (1, 1, 1, 1))
        imp = services.impact()
        self.assertEqual((imp["prototypes_valides"], imp["methodes_en_vigueur"], imp["innovations_mises_en_oeuvre"]), (1, 1, 1))


class TransfertTests(Base):
    def test_action_acquis_application(self):
        comp = Referentiel.objects.get(type_referentiel="COMPETENCE", libelle="Métrologie des températures")
        c = self.as_(self.charge)
        r = c.post(API + "transferts/", {"intitule": "Transfert : surveillance connectée", "public": "ENTREPRISE", "date_debut": "2026-11-01", "date_fin": "2026-11-03"}, format="json")
        self.assertEqual(r.status_code, 400)  # entreprise requise
        r = c.post(API + "transferts/", {"intitule": "Transfert : surveillance connectée", "public": "INTERNE", "competences": [comp.pk], "experts": [self.membre.pk],
                                         "date_debut": "2026-11-01", "date_fin": "2026-11-03", "nombre_heures": 12}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        aid = r.data["id"]
        self.assertEqual(r.data["competences_libelles"], ["Métrologie des températures"])
        self.assertEqual(c.post(API + f"transferts/{aid}/terminer/").status_code, 400)  # aucun bénéficiaire
        b1 = c.post(API + "beneficiaires/", {"action": aid, "nom": "Koné A.", "niveau_avant": 1, "niveau_apres": 3}, format="json").data["id"]
        b2 = c.post(API + "beneficiaires/", {"action": aid, "nom": "Yao B.", "niveau_avant": 2}, format="json").data["id"]
        self.assertEqual(c.post(API + f"transferts/{aid}/terminer/").status_code, 400)  # acquis non évalués
        c.patch(API + f"beneficiaires/{b2}/", {"niveau_apres": 2}, format="json")
        self.assertEqual(c.post(API + f"transferts/{aid}/terminer/", {"bilan": "Bonne appropriation"}, format="json").data["statut"], "TERMINEE")
        # évaluation de l'application, après la fin de l'action
        c.patch(API + f"beneficiaires/{b1}/", {"application": "APPLIQUEE", "date_evaluation_application": "2027-02-01"}, format="json")
        c.patch(API + f"beneficiaires/{b2}/", {"application": "NON_APPLIQUEE"}, format="json")
        bilan = c.get(API + f"transferts/{aid}/").data["bilan_chiffre"]
        self.assertEqual((bilan["taux_acquisition"], bilan["taux_application"]), (50.0, 50.0))
        self.assertEqual(self.as_(self.umembre).get(API + "transferts/").status_code, 403)
