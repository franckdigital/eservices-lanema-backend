from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Direction, UserProfile
from daaf_moyens_generaux.models import ReservationSalle, Salle
from dfir_elearning.models import CertificatFormation
from dfir_formateurs.models import FormateurDFIR
from dfir_participants.models import EntrepriseDFIR, ParticipantDFIR
from dfir_socle.models import AffectationFonction
from dfir_socle.services import NOM_DFIR
from workflow import engine

from . import services
from .models import DemandeFormation, Formation, InscriptionParticipant, PlanFormation, SessionFormation

API = "/api/dfir/formations/gestion/"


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
        cls.directeur = creer("directeur", "DIRECTEUR", cls.dfir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.fuser = creer("formateur", "AGENT", cls.dfir)
        cls.autre_f_user = creer("formateur2", "AGENT", cls.dfir)
        cls.agent = creer("agent", "AGENT", cls.dfir)
        cls.assistant = creer("assistant", "AGENT", cls.dfir)
        AffectationFonction.objects.create(user=cls.assistant, fonction="DFIR_AGENT_ADMIN")
        AffectationFonction.objects.create(user=cls.chef, fonction="DFIR_CHEF_FORMATION")
        AffectationFonction.objects.create(user=cls.fuser, fonction="DFIR_FORMATEUR")
        AffectationFonction.objects.create(user=cls.autre_f_user, fonction="DFIR_FORMATEUR")
        cls.formateur = FormateurDFIR.objects.create(user=cls.fuser, specialite="Métrologie", date_qualification=date(2020, 1, 1))
        cls.formateur2 = FormateurDFIR.objects.create(user=cls.autre_f_user, specialite="Qualité", date_qualification=date(2020, 1, 1))
        cls.salle = Salle.objects.create(nom="Salle A", capacite=20)
        cls.ent = EntrepriseDFIR.objects.create(nom="SOTRA Industrie")
        cls.formation = Formation.objects.create(reference="F-001", titre="Métrologie des masses", certifiante=True, duree_heures=14,
                                                 note_reussite=Decimal("12"), assiduite_min=50)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def session(self, capacite=0, **kw):
        return SessionFormation.objects.create(formation=self.formation, date_debut=timezone.now(), capacite_max=capacite, code="SES-T", **kw)

    def participant(self, nom, email=""):
        return ParticipantDFIR.objects.create(nom=nom, prenom="P", email=email, entreprise=self.ent)


class DemandeTests(Base):
    def test_demande_circuit_et_planification(self):
        c = self.as_(self.agent)
        r = c.post(API + "demandes/", {"origine": "ENTREPRISE", "entreprise": self.ent.pk, "contact_nom": "M. Kone", "intitule": "Étalonnage des balances",
                                       "besoin": "Former 8 techniciens", "nombre_participants": 8, "lieu_souhaite": "SITE_CLIENT"}, format="json")
        # l'agent sans fonction n'a pas le droit de saisie
        self.assertEqual(r.status_code, 403)
        c = self.as_(self.assistant)
        r = c.post(API + "demandes/", {"origine": "ENTREPRISE", "entreprise": self.ent.pk, "contact_nom": "M. Kone", "intitule": "Étalonnage des balances",
                                       "besoin": "Former 8 techniciens", "nombre_participants": 8, "lieu_souhaite": "SITE_CLIENT"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        d = DemandeFormation.objects.get(pk=r.data["id"])
        self.assertTrue(d.numero.startswith("DF-"))
        # planification impossible avant validation
        self.assertEqual(c.post(API + f"demandes/{d.pk}/planifier/", {"date_debut": timezone.now().isoformat()}, format="json").status_code, 400)
        r = c.post(API + f"demandes/{d.pk}/soumettre/")
        self.assertEqual(r.data["statut"], "EN_VALIDATION")
        # en validation : seule l'analyse est modifiable
        self.assertEqual(c.patch(API + f"demandes/{d.pk}/", {"intitule": "Autre"}, format="json").status_code, 400)
        self.assertEqual(c.patch(API + f"demandes/{d.pk}/", {"analyse": "Faisable sur site", "faisable": True}, format="json").status_code, 200)
        d.refresh_from_db()
        inst = d.instance_validation
        engine.decider(inst, self.chef, "APPROUVE")  # analyse : chef de service Formation
        engine.decider(inst, self.directeur, "APPROUVE")  # validation du directeur
        d.refresh_from_db()
        self.assertEqual(d.statut, "VALIDEE")
        r = c.post(API + f"demandes/{d.pk}/planifier/", {"date_debut": timezone.now().isoformat()}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        s = SessionFormation.objects.get(pk=r.data["session"])
        self.assertEqual(s.formation.type_formation, "SUR_MESURE")
        self.assertEqual(s.capacite_max, 8)
        self.assertEqual(s.entreprise, self.ent)
        d.refresh_from_db()
        self.assertEqual(d.statut, "PLANIFIEE")

    def test_rejet_motive(self):
        d = services.creer_demande({"origine": "PARTICULIER", "contact_nom": "A", "intitule": "X", "besoin": "Y"}, self.assistant)
        services.soumettre_demande(d, self.assistant)
        d.refresh_from_db()
        engine.decider(d.instance_validation, self.chef, "REJETE", "Hors compétences du LANEMA")
        d.refresh_from_db()
        self.assertEqual(d.statut, "REJETEE")
        self.assertEqual(d.motif, "Hors compétences du LANEMA")


class SeanceTests(Base):
    def test_reservation_salle_et_conflits(self):
        s = self.session(salle=self.salle)
        c = self.as_(self.chef)
        j = (timezone.localdate() + timedelta(days=10)).isoformat()
        r = c.post(API + f"sessions/{s.pk}/seances/", {"date": j, "heure_debut": "08:00", "heure_fin": "12:00", "formateur": self.formateur.pk}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data["salle"], self.salle.pk)  # salle de la session par défaut
        self.assertEqual(ReservationSalle.objects.filter(salle=self.salle).count(), 1)
        # même salle, créneau chevauchant -> refus
        s2 = self.session()
        r = c.post(API + f"sessions/{s2.pk}/seances/", {"date": j, "heure_debut": "11:00", "heure_fin": "13:00", "salle": self.salle.pk}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Salle A", str(r.data))
        # même formateur au même moment -> refus
        r = c.post(API + f"sessions/{s2.pk}/seances/", {"date": j, "heure_debut": "09:00", "heure_fin": "10:00", "formateur": self.formateur.pk}, format="json")
        self.assertEqual(r.status_code, 400)
        # créneau libre -> accepté, dates de session synchronisées
        r = c.post(API + f"sessions/{s.pk}/seances/", {"date": j, "heure_debut": "13:00", "heure_fin": "17:00"}, format="json")
        self.assertEqual(r.status_code, 201)
        s.refresh_from_db()
        self.assertEqual(timezone.localtime(s.date_fin_prevue).hour, 17)
        # suppression : la réservation est libérée
        self.assertEqual(c.delete(API + f"seances/{r.data['id']}/").status_code, 204)
        self.assertEqual(ReservationSalle.objects.filter(salle=self.salle).count(), 1)
        # annulation de la session : toutes les réservations libérées
        c.post(API + f"sessions/{s.pk}/annuler/", {"motif": "Report"}, format="json")
        self.assertEqual(ReservationSalle.objects.filter(salle=self.salle).count(), 0)

    def test_capacite_salle(self):
        c = self.as_(self.chef)
        r = c.post(API + "sessions/", {"formation": self.formation.pk, "date_debut": timezone.now().isoformat(), "salle": self.salle.pk, "capacite_max": 30}, format="json")
        self.assertEqual(r.status_code, 400)
        r = c.post(API + "sessions/", {"formation": self.formation.pk, "date_debut": timezone.now().isoformat(), "salle": self.salle.pk, "capacite_max": 15}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertTrue(r.data["code"].startswith("SES-"))


class InscriptionTests(Base):
    def test_liste_attente_et_promotion(self):
        s = self.session(capacite=2)
        c = self.as_(self.chef)
        ids = []
        for n in ("A", "B", "C", "D"):
            r = c.post(API + f"sessions/{s.pk}/inscrire/", {"nom": n, "email": f"{n.lower()}@x.ci"}, format="json")
            self.assertEqual(r.status_code, 201, r.data)
            ids.append(r.data["id"])
        st = list(InscriptionParticipant.objects.filter(pk__in=ids).order_by("pk").values_list("statut", "rang_attente"))
        self.assertEqual(st, [("INSCRIT", None), ("INSCRIT", None), ("LISTE_ATTENTE", 1), ("LISTE_ATTENTE", 2)])
        # doublon refusé
        p = InscriptionParticipant.objects.get(pk=ids[0]).participant
        self.assertEqual(c.post(API + f"sessions/{s.pk}/inscrire/", {"participant": p.pk}, format="json").status_code, 400)
        r = c.post(API + f"inscriptions/{ids[0]}/annuler/", {"motif": "Indisponible"}, format="json")
        self.assertEqual(r.data["promu"], "C")
        st = dict(InscriptionParticipant.objects.filter(pk__in=ids).values_list("pk", "statut"))
        self.assertEqual(st[ids[2]], "INSCRIT")
        self.assertEqual(InscriptionParticipant.objects.get(pk=ids[3]).rang_attente, 1)


class DeroulementTests(Base):
    def preparer(self):
        s = self.session(formateur=self.formateur)
        hier = timezone.localdate() - timedelta(days=1)
        s1 = services.enregistrer_seance(s, {"date": hier, "heure_debut": time(8), "heure_fin": time(12)})
        s2 = services.enregistrer_seance(s, {"date": hier, "heure_debut": time(13), "heure_fin": time(17)})
        a = services.inscrire(s, self.participant("Assidu", "assidu@x.ci"))
        b = services.inscrire(s, self.participant("Absent"))
        return s, s1, s2, a, b

    def test_emargement_resultats_cloture_et_documents(self):
        s, s1, s2, a, b = self.preparer()
        # un formateur qui n'intervient pas dans la session ne peut pas émarger
        r = self.as_(self.autre_f_user).post(API + f"seances/{s1.pk}/emargement/", [{"inscription": a.pk, "present": True}], format="json")
        self.assertEqual(r.status_code, 403)
        c = self.as_(self.fuser)
        r = c.post(API + f"seances/{s1.pk}/emargement/", [{"inscription": a.pk, "present": True}, {"inscription": b.pk, "present": True}], format="json")
        self.assertEqual(r.status_code, 200, r.data)
        c.post(API + f"seances/{s2.pk}/emargement/", [{"inscription": a.pk, "present": True}, {"inscription": b.pk, "present": False, "motif_absence": "Malade"}], format="json")
        s.refresh_from_db()
        self.assertEqual(s.statut, "EN_COURS")
        self.assertEqual(services.assiduite(a), 100.0)
        self.assertEqual(services.assiduite(b), 50.0)
        # notes : réussite calculée (note >= 12 et assiduité >= 50 %)
        r = c.post(API + f"sessions/{s.pk}/resultats/", [{"inscription": a.pk, "note_initiale": 8, "note_finale": 15}, {"inscription": b.pk, "note_initiale": 9, "note_finale": 10}], format="json")
        self.assertEqual(r.status_code, 200, r.data)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertTrue(a.reussite)
        self.assertFalse(b.reussite)
        self.assertEqual(c.post(API + f"sessions/{s.pk}/resultats/", [{"inscription": a.pk, "note_finale": 25}], format="json").status_code, 400)
        # le formateur ne clôture pas (service Formation)
        self.assertEqual(c.post(API + f"sessions/{s.pk}/cloturer/").status_code, 403)
        c = self.as_(self.chef)
        self.assertEqual(c.post(API + f"sessions/{s.pk}/delivrer/").status_code, 400)  # pas encore close
        self.assertEqual(c.post(API + f"sessions/{s.pk}/cloturer/").status_code, 200)
        r = c.post(API + f"sessions/{s.pk}/delivrer/")
        self.assertEqual(r.data["crees"], 2)
        ca = CertificatFormation.objects.get(inscription=a)
        cb = CertificatFormation.objects.get(inscription=b)
        self.assertEqual((ca.type_document, cb.type_document), ("CERTIFICAT", "ATTESTATION"))
        self.assertTrue(ca.numero.startswith("CERT-DFIR-"))
        self.assertTrue(cb.numero.startswith("ATT-DFIR-"))
        a.refresh_from_db()
        self.assertTrue(a.certifie)
        # relance : pas de doublon
        self.assertEqual(c.post(API + f"sessions/{s.pk}/delivrer/").data["crees"], 0)
        # PDF avec QR, vérification publique, annulation (validation requise)
        r = c.get(API + f"documents/{ca.pk}/pdf/")
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertTrue(r.content.startswith(b"%PDF"))
        pub = APIClient()
        self.assertTrue(pub.get(f"/api/dfir/elearning/verifier/{ca.code_verification}/").data["valide"])
        self.assertEqual(self.as_(self.assistant).post(API + f"documents/{ca.pk}/annuler/", {"motif": "Erreur de nom"}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.chef).post(API + f"documents/{ca.pk}/annuler/", {"motif": ""}, format="json").status_code, 400)
        r = self.as_(self.directeur).post(API + f"documents/{ca.pk}/annuler/", {"motif": "Erreur de nom"}, format="json")
        self.assertTrue(r.data["annule"])
        v = pub.get(f"/api/dfir/elearning/verifier/{ca.code_verification}/").data
        self.assertFalse(v["valide"])
        a.refresh_from_db()
        self.assertFalse(a.certifie)

    def test_emargement_regles(self):
        s, s1, s2, a, b = self.preparer()
        futur = services.enregistrer_seance(s, {"date": timezone.localdate() + timedelta(days=3), "heure_debut": time(8), "heure_fin": time(9)})
        c = self.as_(self.chef)
        self.assertEqual(c.post(API + f"seances/{futur.pk}/emargement/", [{"inscription": a.pk, "present": True}], format="json").status_code, 400)
        # clôture impossible sans émargement
        self.assertEqual(c.post(API + f"sessions/{s.pk}/cloturer/").status_code, 400)
        c.post(API + f"seances/{s1.pk}/emargement/", [{"inscription": a.pk, "present": True}], format="json")
        # séance émargée : ni suppression, ni annulation de l'inscription présente
        self.assertEqual(c.delete(API + f"seances/{s1.pk}/").status_code, 400)
        self.assertEqual(c.post(API + f"inscriptions/{a.pk}/annuler/").status_code, 400)
        # documents PDF
        for url in (f"sessions/{s.pk}/convocations/", f"seances/{s1.pk}/feuille/"):
            r = c.get(API + url)
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.content.startswith(b"%PDF"))
        r = c.post(API + f"sessions/{s.pk}/envoyer-convocations/")
        self.assertEqual(r.data["envoyes"], 1)
        self.assertEqual(r.data["sans_email"], ["P Absent"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].attachments[0][2], "application/pdf")

    def test_intervenant_sans_droit_limite_a_ses_sessions(self):
        expert = creer("expert", "AGENT", self.dfir)
        AffectationFonction.objects.create(user=expert, fonction="DFIR_EXPERT")  # aucun droit sur le module Formations
        fx = FormateurDFIR.objects.create(user=expert, date_qualification=date(2019, 1, 1))
        s, s1, s2, a, b = self.preparer()
        autre = self.session()
        c = self.as_(expert)
        self.assertEqual(rows(c.get(API + "sessions/")), [])
        s.formateurs_associes.add(fx)
        self.assertEqual([x["id"] for x in rows(c.get(API + "sessions/"))], [s.pk])
        self.assertEqual(c.get(API + f"sessions/{autre.pk}/").status_code, 404)
        self.assertEqual(c.get(API + "references/").data["participants"], [])
        self.assertEqual(c.post(API + f"seances/{s1.pk}/emargement/", [{"inscription": a.pk, "present": True}], format="json").status_code, 200)
        self.assertEqual(c.post(API + f"sessions/{s.pk}/inscrire/", {"nom": "Z"}, format="json").status_code, 403)
        self.assertEqual(c.get(API + "tableau/").status_code, 403)
        self.assertEqual(c.get(API + "demandes/").status_code, 403)

    def test_reussite_manuelle_sans_regle(self):
        self.formation.note_reussite = None
        self.formation.save()
        s, s1, s2, a, b = self.preparer()
        services.emarger(s1, [{"inscription": a.pk, "present": True}], self.chef)
        services.saisir_resultats(s, [{"inscription": a.pk, "note_finale": 5, "reussite": True}])
        a.refresh_from_db()
        self.assertTrue(a.reussite)  # décision du formateur, aucune règle chiffrée imposée


class PlanTests(Base):
    def test_plan_suivi_et_validation(self):
        c = self.as_(self.chef)
        r = c.post(API + "plans/", {"annee": 2026, "titre": "Plan 2026"}, format="json")
        plan = PlanFormation.objects.get(pk=r.data["id"])
        self.assertEqual(c.post(API + f"plans/{plan.pk}/valider/").status_code, 403)  # validation : directeur
        self.assertEqual(self.as_(self.directeur).post(API + f"plans/{plan.pk}/valider/").status_code, 400)  # plan vide
        c = self.as_(self.chef)
        r = c.post(API + "lignes-plan/", {"plan": plan.pk, "formation": self.formation.pk, "intitule": "Métrologie", "trimestre": 2, "sessions_prevues": 2,
                                          "participants_prevus": 20, "budget_prevu": "1000000"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        s = self.session(ligne_plan_id=r.data["id"], cout_revient=Decimal("400000"))
        services.inscrire(s, self.participant("X"))
        s.statut = "TERMINEE"
        s.save()
        d = c.get(API + f"plans/{plan.pk}/").data
        self.assertEqual(d["totaux"]["sessions_realisees"], 1)
        self.assertEqual(d["totaux"]["taux_realisation"], 50.0)
        self.assertEqual(d["lignes"][0]["participants_formes"], 1)
        self.assertEqual(d["totaux"]["cout_realise"], Decimal("400000"))
        r = self.as_(self.directeur).post(API + f"plans/{plan.pk}/valider/")
        self.assertEqual(r.data["statut"], "VALIDE")

    def test_tableau_et_references(self):
        c = self.as_(self.chef)
        r = c.get(API + "tableau/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("a_traiter", r.data)
        r = c.get(API + "references/")
        self.assertEqual(r.data["niveau"], 3)
        self.assertEqual(self.as_(self.agent).get(API + "references/").status_code, 403)
