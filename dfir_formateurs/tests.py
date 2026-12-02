import shutil
import tempfile
from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Direction, UserProfile
from dfir_formations import services as fs
from dfir_formations.models import Formation, SessionFormation
from dfir_participants.models import ParticipantDFIR
from dfir_socle.models import AffectationFonction, Referentiel
from dfir_socle.services import NOM_DFIR
from expenses.models import DossierDepense
from referentiels.models import ExerciceBudgetaire, Tiers

from . import services
from .models import AffectationIntervenant, FormateurDFIR, Indisponibilite, Vacation

API = "/api/dfir/formateurs/gestion/"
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
        cls.assistant = creer("assistant", "AGENT", cls.dfir)
        cls.gestionnaire = creer("gestionnaire", "AGENT", cls.dfir)
        cls.agent = creer("agent", "AGENT", cls.dfir)
        cls.fuser = creer("formateur", "AGENT", cls.dfir)
        for u, f in ((cls.chef, "DFIR_CHEF_FORMATION"), (cls.assistant, "DFIR_AGENT_ADMIN"), (cls.gestionnaire, "DFIR_GESTIONNAIRE_FIN"), (cls.fuser, "DFIR_FORMATEUR")):
            AffectationFonction.objects.create(user=u, fonction=f)
        cls.interne = FormateurDFIR.objects.create(user=cls.fuser, type_intervenant="INTERNE")
        cls.tiers = Tiers.objects.create(raison_sociale="Cabinet Expert Conseil", type_tiers="FOURNISSEUR")
        cls.externe = FormateurDFIR.objects.create(type_intervenant="EXTERNE", categorie="FORMATEUR_EXPERT", nom="Kacou", prenom="Alain", organisme="Université FHB",
                                                   tarif_horaire=Decimal("25000"), tiers=cls.tiers)
        cls.comp = Referentiel.objects.get(type_referentiel="COMPETENCE", libelle="Étalonnage des masses et balances")
        cls.formation = Formation.objects.create(reference="F-1", titre="Métrologie", duree_heures=8)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def session(self, formateur, jours):
        s = SessionFormation.objects.create(formation=self.formation, formateur=formateur, date_debut=timezone.now(), code=f"S-{SessionFormation.objects.count()}")
        seances = [fs.enregistrer_seance(s, {"date": j, "heure_debut": time(8), "heure_fin": time(12)}) for j in jours]
        return s, seances


class RepertoireTests(Base):
    def test_creation_interne_externe_et_tarif(self):
        c = self.as_(self.assistant)
        self.assertEqual(c.post(API + "intervenants/", {"type_intervenant": "INTERNE", "categorie": "EXPERT"}, format="json").status_code, 400)  # compte requis
        r = c.post(API + "intervenants/", {"type_intervenant": "EXTERNE", "nom": "Yeo", "prenom": "Awa", "organisme": "INP-HB", "tarif_horaire": "20000"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data["nom_complet"], "Awa Yeo")
        self.assertEqual(c.post(API + "intervenants/", {"type_intervenant": "INTERNE", "user": self.agent.pk, "tarif_horaire": "1000"}, format="json").status_code, 400)
        # consultation : tarif masqué
        AffectationFonction.objects.create(user=self.agent, fonction="DFIR_RESP_QUALITE")
        d = self.as_(self.agent).get(API + f"intervenants/{self.externe.pk}/").data
        self.assertIsNone(d["tarif_horaire"])
        self.assertEqual(d["vacations"], [])
        self.assertEqual(self.as_(self.gestionnaire).get(API + f"intervenants/{self.externe.pk}/").data["tarif_horaire"], "25000.00")

    def test_competences_qualifications_et_recherche(self):
        c = self.as_(self.assistant)
        self.assertEqual(c.post(API + "competences/", {"intervenant": self.externe.pk, "competence": self.comp.pk, "niveau": 4}, format="json").status_code, 201)
        autre = Referentiel.objects.get(type_referentiel="DOMAINE_FORMATION", libelle="Métrologie")
        self.assertEqual(c.post(API + "competences/", {"intervenant": self.externe.pk, "competence": autre.pk}, format="json").status_code, 400)
        piece = SimpleUploadedFile("diplome.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        r = c.post(API + "qualifications/", {"intervenant": self.externe.pk, "type_qualification": "CERTIFICATION", "intitule": "Auditeur ISO 17025",
                                             "date_expiration": (timezone.localdate() + timedelta(days=30)).isoformat(), "piece": piece}, format="multipart")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(any("expire" in a["message"] for a in services.alertes()))
        ids = [x["id"] for x in rows(c.get(API + "intervenants/", {"competence": self.comp.pk, "niveau": 3}))]
        self.assertEqual(ids, [self.externe.pk])
        # l'agent sans fonction n'accède pas au répertoire
        self.assertEqual(self.as_(self.agent).get(API + "intervenants/").status_code, 403)


class DisponibiliteTests(Base):
    def test_indisponibilite_bloque_les_seances_et_signale(self):
        j = timezone.localdate() + timedelta(days=10)
        s, (seance,) = self.session(self.externe, [j])
        r = self.as_(self.assistant).post(API + "indisponibilites/", {"intervenant": self.externe.pk, "date_debut": j.isoformat(), "date_fin": j.isoformat(), "motif": "CONGE"}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(len(r.data["seances_a_reaffecter"]), 1)
        # Lot 2 : une nouvelle séance ce jour-là est refusée
        s2 = SessionFormation.objects.create(formation=self.formation, date_debut=timezone.now())
        with self.assertRaises(Exception) as e:
            fs.enregistrer_seance(s2, {"date": j, "heure_debut": time(14), "heure_fin": time(16), "formateur": self.externe})
        self.assertIn("indisponible", str(e.exception))
        dispo = {d["id"]: d for d in services.disponibles(j, time(14), time(16))}
        self.assertFalse(dispo[self.externe.pk]["disponible"])
        self.assertTrue(dispo[self.interne.pk]["disponible"])

    def test_intervenant_declare_ses_indisponibilites(self):
        c = self.as_(self.fuser)  # formateur : consultation, mais propriétaire de sa fiche
        j = (timezone.localdate() + timedelta(days=3)).isoformat()
        self.assertEqual(c.post(API + "indisponibilites/", {"intervenant": self.interne.pk, "date_debut": j, "date_fin": j}, format="json").status_code, 201)
        self.assertEqual(c.post(API + "indisponibilites/", {"intervenant": self.externe.pk, "date_debut": j, "date_fin": j}, format="json").status_code, 403)
        self.assertEqual(c.get(API + "moi/").data["id"], self.interne.pk)
        self.assertEqual(c.post(API + "competences/", {"intervenant": self.interne.pk, "competence": self.comp.pk}, format="json").status_code, 403)

    def test_affectation_bloquante_et_conflits(self):
        j = timezone.localdate() + timedelta(days=20)
        self.session(self.externe, [j])
        c = self.as_(self.assistant)
        data = {"intervenant": self.externe.pk, "type_activite": "MISSION", "libelle": "Audit à San Pedro", "date_debut": (j - timedelta(days=1)).isoformat(),
                "date_fin": (j + timedelta(days=1)).isoformat(), "bloquant": True}
        r = c.post(API + "affectations/", data, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("anime une séance", str(r.data))
        r = c.post(API + "affectations/", {**data, "type_activite": "ETUDE", "bloquant": False, "heures_prevues": 20}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(c.patch(API + f"affectations/{r.data['id']}/", {"statut": "REALISEE"}, format="json").status_code, 400)  # heures réalisées requises


class EvaluationTests(Base):
    def test_evaluation_par_responsable(self):
        data = {"intervenant": self.externe.pk, "maitrise": 5, "pedagogie": 4, "fiabilite": 3, "commentaire": "Très bon"}
        self.assertEqual(self.as_(self.assistant).post(API + "evaluations/", data, format="json").status_code, 403)  # saisie seulement
        self.assertEqual(self.as_(self.chef).post(API + "evaluations/", {**data, "maitrise": 7}, format="json").status_code, 400)
        r = self.as_(self.chef).post(API + "evaluations/", data, format="json")
        self.assertEqual(r.status_code, 201)
        st = services.statistiques(self.externe)
        self.assertEqual(st["note_responsables"], 4.0)


class VacationTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        call_command("setup_daaf_lot1", verbosity=0)  # circuits DAAF (demande de dépense) et exercice
        j = timezone.localdate()
        ExerciceBudgetaire.objects.get_or_create(code=str(j.year), defaults={"libelle": f"Exercice {j.year}", "date_debut": date(j.year, 1, 1), "date_fin": date(j.year, 12, 31),
                                                                            "statut": "OUVERT", "est_courant": True})

    def preparer(self):
        hier = timezone.localdate() - timedelta(days=1)
        s, seances = self.session(self.externe, [hier - timedelta(days=1), hier, timezone.localdate() + timedelta(days=5)])
        p = ParticipantDFIR.objects.create(nom="P")
        ins = fs.inscrire(s, p)
        for se in seances[:2]:
            fs.emarger(se, [{"inscription": ins.pk, "present": True}], self.chef)
        return s

    def test_vacation_calcul_et_transmission(self):
        s = self.preparer()
        AffectationIntervenant.objects.create(intervenant=self.externe, type_activite="ETUDE", libelle="Étude balances", date_debut=timezone.localdate() - timedelta(days=5),
                                              date_fin=timezone.localdate() - timedelta(days=2), bloquant=False, statut="REALISEE", heures_realisees=Decimal("6"))
        c = self.as_(self.assistant)
        debut, fin = (timezone.localdate() - timedelta(days=30)).isoformat(), timezone.localdate().isoformat()
        # pas de vacation pour un agent du LANEMA
        self.assertEqual(c.post(API + "vacations/", {"intervenant": self.interne.pk, "periode_debut": debut, "periode_fin": fin}, format="json").status_code, 400)
        r = c.post(API + "vacations/", {"intervenant": self.externe.pk, "periode_debut": debut, "periode_fin": fin}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        v = Vacation.objects.get(pk=r.data["id"])
        # 2 séances émargées de 4 h (la séance future ne compte pas) + 6 h d'étude ; 14 h x 25 000
        self.assertEqual(Decimal(r.data["heures"]), Decimal("14"))
        self.assertEqual(Decimal(r.data["montant"]), Decimal("350000"))
        # double comptage impossible
        self.assertEqual(c.post(API + "vacations/", {"intervenant": self.externe.pk, "periode_debut": debut, "periode_fin": fin}, format="json").status_code, 400)
        # transmission : pas par l'agent administratif (saisie)
        self.assertEqual(c.post(API + f"vacations/{v.pk}/transmettre/").status_code, 403)
        r = self.as_(self.gestionnaire).post(API + f"vacations/{v.pk}/transmettre/")
        self.assertEqual(r.status_code, 200, r.data)
        d = DossierDepense.objects.get(pk=r.data["dossier"]["id"])
        self.assertEqual(d.montant_estime, Decimal("350000"))
        self.assertEqual(d.fournisseur, self.tiers)
        self.assertEqual(d.direction, self.dfir)
        self.assertEqual(d.type_depense, "PRESTATION")
        self.assertEqual(d.statut, "EN_VALIDATION")  # circuit DAAF : supérieur du gestionnaire (directeur DFIR), puis DAAF
        self.assertEqual(self.as_(self.assistant).patch(API + f"vacations/{v.pk}/lignes/{v.lignes.first().pk}/", {"heures": "1"}, format="json").status_code, 400)  # transmise : figée

    def test_tarif_manquant_bloque_la_transmission(self):
        self.externe.tarif_horaire = None
        self.externe.save()
        self.preparer()
        c = self.as_(self.chef)
        r = c.post(API + "vacations/", {"intervenant": self.externe.pk, "periode_debut": (timezone.localdate() - timedelta(days=30)).isoformat(), "periode_fin": timezone.localdate().isoformat()}, format="json")
        v = Vacation.objects.get(pk=r.data["id"])
        r = c.post(API + f"vacations/{v.pk}/transmettre/")
        self.assertEqual(r.status_code, 400)
        self.assertIn("tarif", str(r.data))
        l = v.lignes.first()
        self.assertEqual(c.patch(API + f"vacations/{v.pk}/lignes/{l.pk}/", {"tarif_horaire": "30000"}, format="json").status_code, 200)
        self.assertEqual(c.post(API + f"vacations/{v.pk}/transmettre/").status_code, 200)


class TableauTests(Base):
    def test_tableau_interventions_et_nom_affiche(self):
        s = SessionFormation.objects.create(formation=self.formation, formateur=self.externe, date_debut=timezone.now(), code="S-X")
        r = self.as_(self.chef).get(API + "tableau/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["externes"], 1)
        self.assertFalse(any(a["intervenant"] == self.externe.pk for a in r.data["alertes"]))  # tarif et tiers renseignés
        sans = FormateurDFIR.objects.create(type_intervenant="EXTERNE", nom="Sans")
        msgs = [a["message"] for a in services.alertes() if a["intervenant"] == sans.pk]
        self.assertEqual(len(msgs), 2)  # tarif et fiche fournisseur manquants
        self.assertEqual(services.interventions(self.externe)[0]["reference"], "S-X")
        # l'ancienne API des sessions affiche le nom d'un externe sans compte
        self.assertEqual(str(self.externe), "Alain Kacou")
        self.assertEqual(s.formateur.nom_complet, "Alain Kacou")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)
