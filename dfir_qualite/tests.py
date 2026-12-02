import shutil
import tempfile
from datetime import timedelta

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
from dfir_participants.models import ParticipantDFIR
from dfir_socle.models import AffectationFonction
from dfir_socle.services import NOM_DFIR
from dg_qualite.models import NonConformiteQualite

from .models import AmeliorationProgramme, EnqueteQualite, NonConformiteDFIR, ReclamationDFIR
from .views import compute_qualite_kpis

G = "/api/dfir/qualite/gestion/"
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
        cls.qualite = creer("qualite", "AGENT", cls.dfir)
        cls.chef = creer("chef", "CHEF_SERVICE", cls.dfir)
        cls.agent = creer("agent", "AGENT", cls.dfir)  # agent de la DFIR sans fonction
        cls.externe = creer("externe", "AGENT", Direction.objects.create(nom="Autre direction"))
        AffectationFonction.objects.create(user=cls.qualite, fonction="DFIR_RESP_QUALITE")
        AffectationFonction.objects.create(user=cls.chef, fonction="DFIR_CHEF_FORMATION")
        cls.formation = Formation.objects.create(reference="F-Q", titre="Métrologie")
        cls.session = SessionFormation.objects.create(formation=cls.formation, date_debut=timezone.now(), code="S-Q")
        for n in ("A", "B", "C"):
            fs.inscrire(cls.session, ParticipantDFIR.objects.create(nom=n, email=f"{n.lower()}@x.ci" if n != "C" else ""))

    def setUp(self):
        self.c = APIClient()

    def as_(self, u):
        self.c.force_authenticate(u)
        return self.c


class EnqueteTests(Base):
    def test_questionnaire_enquete_reponses_resultats(self):
        c = self.as_(self.qualite)
        q = c.post(G + "questionnaires/", {"code": "SAT-F", "titre": "Satisfaction formation", "cible": "FORMATION", "criteres": [
            {"libelle": "Qualité du contenu", "type_critere": "ECHELLE", "echelle_max": 5}, {"libelle": "Recommanderiez-vous ?", "type_critere": "OUI_NON"},
            {"libelle": "Suggestions", "type_critere": "TEXTE", "obligatoire": False}]}, format="json")
        self.assertEqual(q.status_code, 201, q.data)
        crit = [x["id"] for x in q.data["criteres"]]
        r = c.post(G + "enquetes/", {"questionnaire": q.data["id"], "titre": "Fin de session S-Q", "session": self.session.pk,
                                     "destinataires": [{"nom": "Client", "email": "client@x.ci"}, {"nom": "Doublon", "email": "A@x.ci"}]}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        e = EnqueteQualite.objects.get(pk=r.data["id"])
        self.assertEqual(e.reponses.count(), 3)  # 2 inscrits avec e-mail + 1 ajouté (doublon ignoré)
        self.assertEqual(c.post(G + f"enquetes/{e.pk}/envoyer/").data["envoyes"], 3)
        self.assertEqual(len(mail.outbox), 3)
        pub = APIClient()
        toks = [x.token for x in e.reponses.all()]
        self.assertEqual(len(pub.get(f"/api/dfir/qualite/enquete/{toks[0]}/").data["criteres"]), 3)
        self.assertEqual(pub.post(f"/api/dfir/qualite/enquete/{toks[0]}/", {"valeurs": {str(crit[0]): 4}}, format="json").status_code, 400)  # oui/non manquant
        self.assertEqual(pub.post(f"/api/dfir/qualite/enquete/{toks[0]}/", {"valeurs": {str(crit[0]): 7, str(crit[1]): 1}}, format="json").status_code, 400)
        pub.post(f"/api/dfir/qualite/enquete/{toks[0]}/", {"valeurs": {str(crit[0]): 4, str(crit[1]): 1, str(crit[2]): "Plus de pratique"}}, format="json")
        pub.post(f"/api/dfir/qualite/enquete/{toks[1]}/", {"valeurs": {str(crit[0]): 5, str(crit[1]): 0}}, format="json")
        self.assertEqual(pub.post(f"/api/dfir/qualite/enquete/{toks[1]}/", {"valeurs": {str(crit[0]): 5, str(crit[1]): 0}}, format="json").status_code, 400)
        res = c.get(G + f"enquetes/{e.pk}/").data["resultats"]
        self.assertEqual((res["repondants"], res["taux_reponse"]), (2, 66.7))
        self.assertEqual((res["criteres"][0]["moyenne"], res["criteres"][0]["satisfaction"], res["criteres"][1]["satisfaction"]), (4.5, 90.0, 50.0))
        self.assertEqual(res["criteres"][2]["textes"], ["Plus de pratique"])
        self.assertEqual(res["satisfaction_globale"], 70.0)
        # questionnaire utilisé : critères figés
        self.assertEqual(c.patch(G + f"questionnaires/{q.data['id']}/", {"criteres": [{"libelle": "x"}]}, format="json").status_code, 400)


class ReclamationNCTests(Base):
    def test_reclamation_jusqu_a_la_nc_efficace(self):
        a = self.as_(self.agent)  # tout agent de la DFIR enregistre une réclamation
        r = a.post(G + "reclamations/", {"objet": "Convocation reçue la veille", "description": "Le participant a reçu sa convocation la veille de la formation.",
                                         "canal": "EMAIL", "contact_nom": "SIVOP Agro", "contact_email": "rh@sivop.ci", "session": self.session.pk}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        rid = r.data["id"]
        self.assertEqual(self.as_(self.externe).post(G + "reclamations/", {"objet": "x", "description": "y"}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.agent).post(G + f"reclamations/{rid}/qualifier/", {"fondee": True}, format="json").status_code, 403)
        c = self.as_(self.qualite)
        r = c.post(G + f"reclamations/{rid}/qualifier/", {"fondee": True, "gravite": "MOYENNE", "responsable": self.chef.pk, "delai_jours": 10}, format="json")
        self.assertEqual(r.data["statut"], "EN_TRAITEMENT")
        # le responsable désigné répond
        r = self.as_(self.chef).post(G + f"reclamations/{rid}/repondre/", {"analyse": "Envoi tardif des convocations", "reponse": "Nous vous présentons nos excuses ; les convocations partent désormais 10 jours avant."}, format="json")
        self.assertEqual(r.data["statut"], "REPONDUE")
        self.assertEqual(mail.outbox[-1].to, ["rh@sivop.ci"])
        c = self.as_(self.qualite)
        self.assertEqual(c.post(G + f"reclamations/{rid}/cloturer/").status_code, 400)  # fondée : NC requise
        r = c.post(G + f"reclamations/{rid}/ouvrir-nc/")
        nc = NonConformiteDFIR.objects.get(pk=r.data["id"])
        self.assertEqual((nc.origine, nc.responsable), ("RECLAMATION", self.chef))
        self.assertEqual(NonConformiteQualite.objects.get(pk=nc.nc_dg_id).statut, "OUVERTE")  # report dans le registre de la DG
        self.assertEqual(c.post(G + f"reclamations/{rid}/cloturer/").data["statut"], "TRAITEE")
        # NC : analyse, actions, vérification d'efficacité
        ch = self.as_(self.chef)
        self.assertEqual(ch.post(G + f"non-conformites/{nc.pk}/actions/", {"description": "x", "echeance": "2030-01-01"}, format="json").status_code, 400)  # causes d'abord
        ch.post(G + f"non-conformites/{nc.pk}/analyser/", {"causes": "Pas de délai fixé pour l'envoi des convocations"}, format="json")
        d = ch.post(G + f"non-conformites/{nc.pk}/actions/", {"type_action": "CORRECTIVE", "description": "Envoyer les convocations à J-10", "responsable": self.chef.pk,
                                                               "echeance": (timezone.localdate() + timedelta(days=5)).isoformat()}, format="json").data
        self.assertEqual(d["statut"], "ACTIONS")
        action_id = d["actions"][0]["id"]
        self.assertEqual(self.as_(self.qualite).post(G + f"non-conformites/{nc.pk}/verifier/", {"efficace": True, "verification": "ok"}, format="json").status_code, 400)  # actions non réalisées
        self.as_(self.chef).post(G + f"actions/{action_id}/realiser/", {"commentaire": "Procédure modifiée"}, format="json")
        nc.refresh_from_db()
        self.assertEqual(nc.statut, "A_VERIFIER")
        self.assertEqual(NonConformiteQualite.objects.get(pk=nc.nc_dg_id).statut, "EN_TRAITEMENT")
        self.assertEqual(self.as_(self.chef).post(G + f"non-conformites/{nc.pk}/verifier/", {"efficace": True, "verification": "x"}, format="json").status_code, 403)
        r = self.as_(self.qualite).post(G + f"non-conformites/{nc.pk}/verifier/", {"efficace": False, "verification": "Une convocation encore tardive en novembre"}, format="json")
        self.assertEqual(r.data["statut"], "ACTIONS")  # inefficace : nouvelle action
        self.as_(self.chef).post(G + f"non-conformites/{nc.pk}/actions/", {"type_action": "PREVENTIVE", "description": "Alerte automatique à J-12", "echeance": "2030-01-01"}, format="json")
        nc.refresh_from_db()
        a2 = nc.actions.exclude(pk=action_id).get()
        self.as_(self.qualite).post(G + f"actions/{a2.pk}/realiser/")
        r = self.as_(self.qualite).post(G + f"non-conformites/{nc.pk}/verifier/", {"efficace": True, "verification": "Aucun retard sur 3 sessions"}, format="json")
        self.assertEqual(r.data["statut"], "CLOTUREE")
        self.assertEqual(NonConformiteQualite.objects.get(pk=nc.nc_dg_id).statut, "CLOTUREE")
        k = compute_qualite_kpis()
        self.assertEqual(k["taux_traitement_reclamations"], 100.0)
        self.assertEqual(ReclamationDFIR.objects.get(pk=rid).statut, "TRAITEE")


class ReferentielPropositionTests(Base):
    def test_controles_ecart_et_propositions(self):
        c = self.as_(self.qualite)
        ref = c.post(G + "referentiels/", {"code": "ISO-9001", "titre": "ISO 9001:2015", "version": "2015"}, format="json").data
        x1 = c.post(G + "exigences/", {"referentiel": ref["id"], "reference": "§ 8.2.1", "libelle": "Communication avec les clients", "responsable": self.chef.pk}, format="json").data
        x2 = c.post(G + "exigences/", {"referentiel": ref["id"], "reference": "§ 9.1.2", "libelle": "Satisfaction du client"}, format="json").data
        r = c.post(G + f"exigences/{x1['id']}/controler/", {"date_controle": timezone.localdate().isoformat(), "resultat": "ECART", "constat": "Pas de procédure de convocation",
                                                             "justificatif": SimpleUploadedFile("preuve.pdf", b"%PDF")}, format="multipart")
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(r.data["nc_numero"].startswith("NC-DFIR-"))
        c.post(G + f"exigences/{x2['id']}/controler/", {"date_controle": timezone.localdate().isoformat(), "resultat": "CONFORME"}, format="multipart")
        conf = c.get(G + f"referentiels/{ref['id']}/").data["conformite"]
        self.assertEqual((conf["controlees"], conf["conformes"], conf["taux_conformite"]), (2, 1, 50.0))
        # proposition d'amélioration : tout agent DFIR propose ; décision (niveau validation) ; réalisation
        p = self.as_(self.agent).post(G + "propositions/", {"titre": "Rappel SMS avant formation", "description": "Envoyer un SMS 2 jours avant.", "formation": self.formation.pk}, format="json").data
        self.assertEqual(self.as_(self.chef).post(G + f"propositions/{p['id']}/decider/", {"statut": "RETENUE"}, format="json").status_code, 403)
        self.assertEqual(self.as_(self.qualite).post(G + f"propositions/{p['id']}/decider/", {"statut": "REJETEE"}, format="json").status_code, 400)  # motif
        self.as_(self.qualite).post(G + f"propositions/{p['id']}/decider/", {"statut": "RETENUE", "responsable": self.chef.pk}, format="json")
        self.assertEqual(self.as_(self.chef).post(G + f"propositions/{p['id']}/decider/", {"statut": "REALISEE"}, format="json").status_code, 400)  # résultat
        r = self.as_(self.chef).post(G + f"propositions/{p['id']}/decider/", {"statut": "REALISEE", "resultat": "Absences réduites de moitié"}, format="json")
        self.assertEqual(r.data["statut"], "REALISEE")
        self.assertTrue(AmeliorationProgramme.objects.filter(formation=self.formation).exists())  # indicateur historique alimenté
        self.assertEqual([x["id"] for x in rows(self.as_(self.agent).get(G + "propositions/"))], [p["id"]])
        self.assertEqual(self.as_(self.agent).get(G + "tableau/").status_code, 403)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)
