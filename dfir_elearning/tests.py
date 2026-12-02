import shutil
import tempfile

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import Direction, UserProfile
from dfir_formations import services as fs
from dfir_formations.models import Formation, SessionFormation
from dfir_formations.views import compute_ressources_pedagogiques_kpis
from dfir_participants.models import ParticipantDFIR
from dfir_socle.models import AffectationFonction
from dfir_socle.services import NOM_DFIR

from . import services
from .models import ClasseVirtuelle, FilForum, Lecon, ProgressionLecon, Quiz, RessourcePedagogique

G = "/api/dfir/elearning/gestion/"
A = "/api/dfir/elearning/apprenant/"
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
        dfir = Direction.objects.get(nom=NOM_DFIR)
        cls.chef = creer("chef", "CHEF_SERVICE", dfir)
        cls.formateur = creer("formateur", "AGENT", dfir)
        cls.agent = creer("agent", "AGENT", dfir)
        AffectationFonction.objects.create(user=cls.chef, fonction="DFIR_CHEF_FORMATION")
        AffectationFonction.objects.create(user=cls.formateur, fonction="DFIR_FORMATEUR")
        cls.formation = Formation.objects.create(reference="F-LMS", titre="Incertitudes de mesure", modalite="HYBRIDE")
        cls.autre_formation = Formation.objects.create(reference="F-X", titre="Autre")
        cls.session = SessionFormation.objects.create(formation=cls.formation, date_debut=timezone.now(), code="S-LMS")
        cls.uapp = User.objects.create_user("apprenant", "apprenant@test.ci", "x")
        cls.participant = ParticipantDFIR.objects.create(nom="Koné", prenom="Awa", email="awa@test.ci", user=cls.uapp)
        fs.inscrire(cls.session, cls.participant)
        cls.uautre = User.objects.create_user("autreapp", "b@test.ci", "x")
        cls.autre_participant = ParticipantDFIR.objects.create(nom="Yao", user=cls.uautre)

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c

    def quiz(self, seuil=60, tentatives=2):
        c = self.as_(self.formateur)
        q = c.post(G + "quiz/", {"formation": self.formation.pk, "titre": "Quiz module 1", "seuil_reussite": seuil, "tentatives_max": tentatives}, format="json").data
        q1 = c.post(G + "questions/", {"quiz": q["id"], "enonce": "L'incertitude-type est un écart-type ?", "type_question": "VRAI_FAUX",
                                       "choix": [{"libelle": "Vrai", "correct": True}, {"libelle": "Faux", "correct": False}]}, format="json").data
        q2 = c.post(G + "questions/", {"quiz": q["id"], "enonce": "Composantes de type A ?", "type_question": "MULTIPLE", "points": 2,
                                       "choix": [{"libelle": "Répétabilité", "correct": True}, {"libelle": "Reproductibilité", "correct": True}, {"libelle": "Certificat d'étalonnage", "correct": False}]},
                    format="json").data
        return q, q1, q2


class BibliothequeTests(Base):
    def test_versions_validation_et_diffusion(self):
        c = self.as_(self.formateur)
        r = c.post(G + "ressources/", {"code": "sup-inc-01", "titre": "Support : incertitudes", "type_ressource": "SUPPORT", "formations": [self.formation.pk]}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        rid = r.data["id"]
        self.assertEqual(r.data["code"], "SUP-INC-01")
        self.assertEqual(c.post(G + f"ressources/{rid}/versions/", {}, format="multipart").status_code, 400)
        r = c.post(G + f"ressources/{rid}/versions/", {"fichier": SimpleUploadedFile("v1.pdf", b"%PDF-1.4")}, format="multipart")
        v1 = r.data["versions"][0]["id"]
        self.assertEqual(c.post(G + f"ressources/{rid}/versions/", {"url": "https://exemple.org/v"}, format="multipart").status_code, 400)  # déjà une en préparation
        c.post(G + f"ressources/{rid}/versions/{v1}/soumettre/")
        self.assertEqual(c.post(G + f"ressources/{rid}/versions/{v1}/decider/", {"valider": True}, format="json").status_code, 403)  # formateur : saisie
        # l'apprenant ne voit pas une ressource non validée
        Lecon.objects.create(formation=self.formation, titre="Cours 1", ressource_id=rid)
        self.assertEqual(self.as_(self.uapp).get(A + f"ressources/{rid}/").status_code, 400)
        r = self.as_(self.chef).post(G + f"ressources/{rid}/versions/{v1}/decider/", {"valider": True}, format="json")
        self.assertEqual(r.data["en_vigueur"]["numero"], 1)
        # v2 validée : v1 remplacée
        c = self.as_(self.formateur)
        r = c.post(G + f"ressources/{rid}/versions/", {"url": "https://videos.exemple.org/incertitudes"}, format="multipart")
        v2 = r.data["versions"][0]["id"]
        c.post(G + f"ressources/{rid}/versions/{v2}/soumettre/")
        r = self.as_(self.chef).post(G + f"ressources/{rid}/versions/{v2}/decider/", {"valider": True}, format="json")
        self.assertEqual([v["statut"] for v in r.data["versions"]], ["VALIDEE", "REMPLACEE"])
        # apprenant inscrit : lien de la version en vigueur, téléchargement compté ; autre apprenant refusé
        r = self.as_(self.uapp).get(A + f"ressources/{rid}/")
        self.assertEqual(r.data["url"], "https://videos.exemple.org/incertitudes")
        self.assertEqual(self.as_(self.uautre).get(A + f"ressources/{rid}/").status_code, 403)
        self.assertEqual(RessourcePedagogique.objects.get(pk=rid).version_en_vigueur().telechargements, 1)
        k = compute_ressources_pedagogiques_kpis()
        self.assertEqual((k["nombre_supports_crees"], k["nombre_telechargements_ressources"], k["taux_mise_a_jour_contenus"]), (1, 1, 100.0))
        self.assertEqual(self.as_(self.agent).get(G + "ressources/").status_code, 403)


class QuizTests(Base):
    def test_quiz_correction_automatique_tentatives_progression(self):
        q, q1, q2 = self.quiz()
        c = self.as_(self.formateur)
        bad = c.post(G + "questions/", {"quiz": q["id"], "enonce": "Sans bonne réponse", "choix": [{"libelle": "a"}, {"libelle": "b"}]}, format="json").data
        self.assertEqual(c.post(G + f"quiz/{q['id']}/publier/").status_code, 400)
        c.delete(G + f"questions/{bad['id']}/")
        self.assertTrue(c.post(G + f"quiz/{q['id']}/publier/").data["publie"])
        lecon = Lecon.objects.create(formation=self.formation, titre="Leçon 1", url_contenu="https://exemple.org")
        a = self.as_(self.uapp)
        self.assertEqual(a.get(A + f"quiz/{q['id']}/").status_code, 200)
        self.assertNotIn("correct", str(a.get(A + f"quiz/{q['id']}/").data))  # les bonnes réponses ne sont pas exposées
        vrai, faux = (x["id"] for x in q1["choix"])
        rep, repro, cert = (x["id"] for x in q2["choix"])
        r = a.post(A + f"quiz/{q['id']}/", {"reponses": {str(q1["id"]): [vrai], str(q2["id"]): [rep]}}, format="json")
        self.assertEqual((float(r.data["score"]), r.data["reussi"], r.data["tentatives_restantes"]), (33.3, False, 1))  # 1 point sur 3
        r = a.post(A + f"quiz/{q['id']}/", {"reponses": {str(q1["id"]): [vrai], str(q2["id"]): [rep, repro]}}, format="json")
        self.assertEqual((float(r.data["score"]), r.data["reussi"]), (100.0, True))
        self.assertEqual(a.post(A + f"quiz/{q['id']}/", {"reponses": {}}, format="json").status_code, 400)  # tentatives épuisées
        self.assertEqual(self.as_(self.uautre).get(A + f"quiz/{q['id']}/").status_code, 403)
        ProgressionLecon.objects.create(participant=self.participant, lecon=lecon, vu=True)
        cours = self.as_(self.uapp).get(A + f"cours/{self.formation.pk}/").data
        self.assertEqual(cours["progression"]["pourcentage"], 100.0)
        self.assertEqual(cours["quiz"][0]["meilleur_score"], 100.0)
        # quiz passé : questions verrouillées ; suivi des apprenants côté équipe
        self.assertEqual(self.as_(self.formateur).post(G + "questions/", {"quiz": q["id"], "enonce": "x", "choix": [{"libelle": "a", "correct": True}, {"libelle": "b"}]}, format="json").status_code, 400)
        suivi = self.as_(self.chef).get(G + f"cours/{self.formation.pk}/").data["apprenants"]
        self.assertEqual((suivi[0]["nom"], suivi[0]["pourcentage"]), ("Awa Koné", 100.0))


class ForumClasseTests(Base):
    def test_forum_moderation_et_classe_virtuelle(self):
        a = self.as_(self.uapp)
        self.assertEqual(a.post(A + f"forum/{self.formation.pk}/", {"type_fil": "ANNONCE", "titre": "x", "contenu": "y"}, format="json").status_code, 403)
        r = a.post(A + f"forum/{self.formation.pk}/", {"type_fil": "QUESTION", "titre": "Loi de propagation", "contenu": "Comment combiner deux incertitudes ?"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        fil = r.data["id"]
        self.assertEqual(self.as_(self.uautre).get(A + f"forum/{self.formation.pk}/").status_code, 403)
        r = self.as_(self.formateur).post(G + "forum/", {"fil": fil, "contenu": "Somme quadratique des incertitudes-types."}, format="json")
        reponse = r.data["messages"][-1]["id"]
        question = r.data["messages"][0]["id"]
        self.assertEqual(self.as_(self.uapp).post(A + f"forum/{self.formation.pk}/", {"accepter": question}, format="json").status_code, 400)  # la question elle-même
        r = self.as_(self.uapp).post(A + f"forum/{self.formation.pk}/", {"accepter": reponse}, format="json")
        self.assertTrue(r.data["resolu"])
        m = self.as_(self.uapp).post(A + f"forum/{self.formation.pk}/", {"fil": fil, "contenu": "Message hors sujet"}, format="json").data["messages"][-1]["id"]
        c = self.as_(self.formateur)
        self.assertEqual(c.post(G + "forum/", {"action": "masquer", "message": m}, format="json").status_code, 400)  # motif
        c.post(G + "forum/", {"action": "masquer", "message": m, "motif": "Hors sujet"}, format="json")
        msgs = self.as_(self.uapp).get(A + f"forum/{self.formation.pk}/", {"fil": fil}).data["messages"]
        self.assertEqual(msgs[-1]["contenu"], "Message masqué par la modération.")
        self.as_(self.formateur).post(G + "forum/", {"action": "fermer", "fil": fil}, format="json")
        self.assertEqual(self.as_(self.uapp).post(A + f"forum/{self.formation.pk}/", {"fil": fil, "contenu": "encore"}, format="json").status_code, 400)
        r = self.as_(self.chef).post(G + "forum/", {"formation": self.formation.pk, "type_fil": "ANNONCE", "titre": "Classe virtuelle jeudi", "contenu": "Lien envoyé par e-mail."}, format="json")
        self.assertTrue(r.data["epingle"])
        # classe virtuelle : invitations aux inscrits
        r = self.as_(self.formateur).post(G + "classes/", {"session": self.session.pk, "titre": "Questions-réponses", "date_debut": timezone.now().isoformat(),
                                                           "join_url": "https://meet.exemple.org/abc"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        r = self.as_(self.formateur).post(G + f"classes/{r.data['id']}/inviter/")
        self.assertEqual(r.data["envoyes"], 1)
        self.assertIn("meet.exemple.org", mail.outbox[-1].body)
        self.assertIsNotNone(ClasseVirtuelle.objects.get().invitations_le)
        self.assertEqual(FilForum.objects.filter(formation=self.formation).count(), 2)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)
