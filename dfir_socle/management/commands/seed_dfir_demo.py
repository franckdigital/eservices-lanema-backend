"""Comptes de démonstration DFIR (une fonction chacun) et une demande en retard.

DÉMONSTRATION UNIQUEMENT : refuse de s'exécuter quand DEBUG=False (sauf --force sur un environnement de recette).
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.models import Service, UserProfile
from dfir_socle.models import AffectationFonction
from dfir_socle.services import direction_dfir
from workflow import engine
from workflow.models import CircuitValidation, InstanceValidation

MOT_DE_PASSE = "Lanema2024!"
COMPTES = [
    # identifiant, prénom, nom, rôle plateforme, service, fonction DFIR
    ("directeur.dfir.demo", "Mariam", "Diabaté", "DIRECTEUR", None, None),
    ("chef.formation.demo", "Serge", "Koffi", "CHEF_SERVICE", "Service Formation", "DFIR_CHEF_FORMATION"),
    ("chef.recherche.demo", "Aïcha", "Touré", "CHEF_SERVICE", "Service Recherche et Innovation", "DFIR_CHEF_RECHERCHE"),
    ("resp.assistance.demo", "Paul", "N'Dri", "CHEF_SERVICE", "Service Assistance technique", "DFIR_RESP_ASSISTANCE"),
    ("charge.etudes.demo", "Fatou", "Coulibaly", "AGENT", "Service Recherche et Innovation", "DFIR_CHARGE_ETUDES"),
    ("formateur.demo", "Jean", "Yao", "AGENT", "Service Formation", "DFIR_FORMATEUR"),
    ("expert.demo", "Ibrahim", "Bamba", "AGENT", "Service Assistance technique", "DFIR_EXPERT"),
    ("gestionnaire.dfir.demo", "Clarisse", "Aka", "AGENT", None, "DFIR_GESTIONNAIRE_FIN"),
    ("qualite.dfir.demo", "Rose", "Kouamé", "AGENT", None, "DFIR_RESP_QUALITE"),
    ("assistant.dfir.demo", "Kevin", "Gnamien", "AGENT", "Service Formation", "DFIR_AGENT_ADMIN"),
]


class Command(BaseCommand):
    help = "Comptes de démonstration DFIR (fonctions) - jamais en production."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Autorise l'exécution avec DEBUG=False (environnement de recette uniquement).")

    def handle(self, *args, **opts):
        if not settings.DEBUG and not opts["force"]:
            raise CommandError("Refus : DEBUG=False (production ?). Ces comptes ont un mot de passe connu.")
        call_command("setup_dfir_lot1", verbosity=0)
        d = direction_dfir()
        users = {}
        for username, prenom, nom, role, service, fonction in COMPTES:
            u, cree = User.objects.get_or_create(username=username, defaults={"email": f"{username}@lanema.ci", "first_name": prenom, "last_name": nom})
            if cree:
                u.set_password(MOT_DE_PASSE)
                u.save()
            UserProfile.objects.update_or_create(user=u, defaults={"role": role, "direction": d, "service": Service.objects.filter(nom=service, direction=d).first() if service else None})
            if fonction:
                AffectationFonction.objects.get_or_create(user=u, fonction=fonction)
            users[username] = u
        if not InstanceValidation.objects.filter(circuit__code="DFIR_DEMANDE_FORMATION").exists():
            c = CircuitValidation.objects.get(code="DFIR_DEMANDE_FORMATION")
            inst = engine.demarrer(c, objet_type="demo.DemandeFormation", objet_ref="DF-DEMO-001", libelle="Formation à la métrologie des masses - Société démo",
                                   demandeur=users["assistant.dfir.demo"])
            InstanceValidation.objects.filter(pk=inst.pk).update(created_at=timezone.now() - timedelta(days=6))
            c2 = CircuitValidation.objects.get(code="DFIR_PROJET_RECHERCHE")
            engine.demarrer(c2, objet_type="demo.ProjetRecherche", objet_ref="PR-DEMO-001", libelle="Étude de la qualité des eaux de forage", demandeur=users["charge.etudes.demo"])
        self._formations(users)
        self._intervenants(users)
        self._assistance(users)
        self._recherche(users)
        self._innovation(users)
        self._partenariats(users)
        self._lms(users)
        self._qualite(users)
        self._finances(users)
        self._documents(users)
        self._pilotage_et_portail(users)
        self.stdout.write("Comptes DFIR de démonstration (mot de passe : Lanema2024!) :")
        for username, prenom, nom, role, service, fonction in COMPTES:
            self.stdout.write(f"  {username:<24} {fonction or 'Directeur de la DFIR (implicite)'}")
        self.stdout.write("Pages : /dfir/administration, /dfir/gestion-formations, /dfir/formateurs-experts, /dfir/assistance-technique, /dfir/recherche-etudes, /dfir/innovation, /dfir/partenariats, /dfir/lms, /dfir/qualite, /dfir/finances, /dfir/documents, /dfir/pilotage, /dfir/portail (portail entreprise : /dfir/entreprise, contact.ciments.demo@exemple.ci) · DÉMONSTRATION uniquement, ne jamais lancer en production.")

    # ------------------------------------------------------------ Lot 2 : formations
    def _formations(self, users):
        from datetime import date, time
        from decimal import Decimal

        from daaf_moyens_generaux.models import Salle
        from dfir_formateurs.models import FormateurDFIR
        from dfir_formations import services as fs
        from dfir_formations.models import DemandeFormation, Formation, LignePlanFormation, PlanFormation, SessionFormation
        from dfir_participants.models import EntrepriseDFIR, ParticipantDFIR
        from dfir_socle.models import Referentiel
        from revenue.models import Prestation

        if Formation.objects.filter(reference="DEMO-F-01").exists():
            return
        dom = lambda lib: Referentiel.objects.filter(type_referentiel="DOMAINE_FORMATION", libelle__startswith=lib).first()  # noqa: E731
        prest = lambda mot: Prestation.objects.filter(libelle__icontains=mot, direction=direction_dfir()).first()  # noqa: E731
        f1 = FormateurDFIR.objects.get_or_create(user=users["formateur.demo"], defaults={"specialite": "Métrologie", "date_qualification": date(2018, 3, 1)})[0]
        f2 = FormateurDFIR.objects.get_or_create(user=users["expert.demo"], defaults={"specialite": "Qualité et accréditation", "date_qualification": date(2016, 9, 1)})[0]
        s1 = Salle.objects.get_or_create(nom="Salle de formation 1", defaults={"capacite": 25})[0]
        s2 = Salle.objects.get_or_create(nom="Salle de formation 2", defaults={"capacite": 12})[0]
        ents = [EntrepriseDFIR.objects.get_or_create(nom=n, defaults={"secteur_activite": sec})[0]
                for n, sec in [("SIVOP Agro", "Agroalimentaire"), ("Ciments du Sud", "BTP"), ("Énergie Lagunaire", "Énergie")]]
        noms = ["Kouassi", "Traoré", "Konan", "Ouattara", "Yao", "Bamba", "Koné", "Diallo", "Assi", "Gbagbo", "N'Guessan", "Tano", "Brou", "Dosso"]
        prenoms = ["Ange", "Moussa", "Estelle", "Awa", "Marc", "Fanta", "Didier", "Mariam", "Yves", "Linda", "Hervé", "Sandrine", "Eric", "Nadia"]
        import unicodedata

        ascii_ = lambda x: unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode().lower().replace("'", "")  # noqa: E731
        parts = [ParticipantDFIR.objects.create(nom=n, prenom=p, email=f"{ascii_(p)}.{ascii_(n)}@exemple.ci" if i % 4 else "", entreprise=ents[i % 3])
                 for i, (n, p) in enumerate(zip(noms, prenoms))]

        fm = Formation.objects.create(reference="DEMO-F-01", titre="Métrologie de base : mesures et incertitudes", certifiante=True, duree_heures=21, modalite="PRESENTIEL",
                                      domaine=dom("Métrologie"), prestation=prest("métrologie"), note_reussite=Decimal("12"), assiduite_min=75,
                                      objectifs="Comprendre le vocabulaire de la métrologie.\nRaccorder ses instruments.\nÉvaluer une incertitude de mesure simple.",
                                      prerequis="Niveau BAC scientifique ou expérience en laboratoire.", public_cible="Techniciens de laboratoire et responsables qualité",
                                      programme="J1 : vocabulaire, unités SI, traçabilité.\nJ2 : étalonnage et vérification.\nJ3 : incertitudes, exercices et évaluation finale.")
        fi = Formation.objects.create(reference="DEMO-F-02", titre="Sécurité incendie en laboratoire", certifiante=False, duree_heures=7, domaine=dom("Hygiène"),
                                      prestation=prest("incendie"), objectifs="Prévenir et réagir face à un départ de feu en laboratoire.",
                                      public_cible="Tout personnel de laboratoire")
        fq = Formation.objects.create(reference="DEMO-F-03", titre="Préparation à l'accréditation ISO/CEI 17025", certifiante=True, duree_heures=28, modalite="HYBRIDE",
                                      domaine=dom("Qualité"), note_reussite=Decimal("10"), objectifs="Maîtriser les exigences de la norme et préparer l'audit.",
                                      prerequis="Connaissance du fonctionnement d'un laboratoire.", public_cible="Responsables qualité, directeurs de laboratoire")

        plan = PlanFormation.objects.create(annee=2026, titre="Plan de formation 2026 de la DFIR", objectifs="Renforcer l'offre de métrologie et accompagner 5 laboratoires vers l'accréditation.")
        l1 = LignePlanFormation.objects.create(plan=plan, formation=fm, intitule="Métrologie de base", trimestre=4, sessions_prevues=2, participants_prevus=24,
                                               budget_prevu=Decimal("1800000"), recettes_prevues=Decimal("7200000"), responsable=users["chef.formation.demo"])
        l2 = LignePlanFormation.objects.create(plan=plan, formation=fq, intitule="Accréditation ISO/CEI 17025", trimestre=4, sessions_prevues=1, participants_prevus=12,
                                               budget_prevu=Decimal("2500000"), recettes_prevues=Decimal("6000000"), responsable=users["chef.formation.demo"])
        l3 = LignePlanFormation.objects.create(plan=plan, formation=fi, intitule="Sécurité incendie", trimestre=4, sessions_prevues=2, participants_prevus=20,
                                               budget_prevu=Decimal("600000"), recettes_prevues=Decimal("2500000"))
        fs.valider_plan(plan, users["directeur.dfir.demo"])
        PlanFormation.objects.create(annee=2027, titre="Plan de formation 2027 (projet)", objectifs="À arrêter avec la Direction générale.")

        def session(formation, ligne, salle, formateur, cap, cout=None):
            return SessionFormation.objects.create(formation=formation, ligne_plan=ligne, salle=salle, formateur=formateur, capacite_max=cap, cout_revient=cout,
                                                   date_debut=timezone.now(), code=fs._numero("SES", SessionFormation, "code"))

        def seances(s, jours, formateur=None):
            return [fs.enregistrer_seance(s, {"date": j, "heure_debut": time(8, 30), "heure_fin": time(16, 30), "formateur": formateur}) for j in jours]

        # Session terminée : émargement, notes, satisfaction, clôture, documents
        sa = session(fm, l1, s1, f1, 12, Decimal("850000"))
        sea = seances(sa, [date(2026, 10, 14), date(2026, 10, 15), date(2026, 10, 16)], f1)
        ins = [fs.inscrire(sa, p) for p in parts[:9]]
        for k, se in enumerate(sea):
            fs.emarger(se, [{"inscription": i.pk, "present": not (j == 7 and k > 0) and not (j == 3 and k == 2), "motif_absence": "Raison professionnelle"} for j, i in enumerate(ins)],
                       users["formateur.demo"])
        notes = [(9, 15), (7, 13.5), (11, 16), (8, 12), (6, 9.5), (10, 14), (8, 12.5), (5, 8), (9, 11)]
        fs.saisir_resultats(sa, [{"inscription": i.pk, "note_initiale": a, "note_finale": b} for i, (a, b) in zip(ins, notes)])
        for i, (ns, nf) in zip(ins[:6], [(5, 5), (4, 5), (4, 4), (5, 4), (3, 4), (4, 5)]):
            i.note_session, i.note_formateur, i.date_evaluation = ns, nf, timezone.now()
            i.save(update_fields=["note_session", "note_formateur", "date_evaluation"])
        fs.cloturer_session(sa)
        fs.delivrer_documents(sa)

        # Session en cours
        sb = session(fq, l2, s2, f2, 12)
        sb.formateurs_associes.add(f1)
        seb = seances(sb, [date(2026, 11, 27), date(2026, 11, 28), date(2026, 12, 3), date(2026, 12, 4)], f2)
        insb = [fs.inscrire(sb, p) for p in parts[5:13]]
        for se in seb[:2]:
            fs.emarger(se, [{"inscription": i.pk, "present": j != 2} for j, i in enumerate(insb)], users["expert.demo"])
        fs.saisir_resultats(sb, [{"inscription": i.pk, "note_initiale": 8 + j % 4} for j, i in enumerate(insb)])

        # Session à venir, complète avec liste d'attente
        sc = session(fi, l3, s2, f1, 6)
        seances(sc, [date(2026, 12, 15)], f1)
        for p in parts[:8]:
            fs.inscrire(sc, p)

        # Demandes de formation
        assistant, chef, directeur = users["assistant.dfir.demo"], users["chef.formation.demo"], users["directeur.dfir.demo"]
        d1 = fs.creer_demande({"origine": "ENTREPRISE", "entreprise": ents[1], "contact_nom": "M. Coulibaly (laboratoire)", "contact_email": "labo@cimentsdusud.ci",
                               "intitule": "Étalonnage et vérification des balances", "besoin": "Former 6 techniciens à la vérification interne des balances du laboratoire de contrôle.",
                               "nombre_participants": 6, "lieu_souhaite": "SITE_CLIENT", "periode_souhaitee": "Janvier 2027"}, assistant)
        d1.responsable, d1.analyse, d1.faisable = chef, "Faisable sur site avec les masses étalons du LANEMA. 2 jours.", True
        d1.programme_propose = "J1 : principes, masses étalons, vérification.\nJ2 : pratique sur les balances du client et rédaction des procédures."
        d1.save()
        fs.soumettre_demande(d1, assistant)
        engine.decider(d1.instance_validation, chef, "APPROUVE", "Faisable")
        engine.decider(d1.instance_validation, directeur, "APPROUVE")
        d1.refresh_from_db()
        sd = fs.planifier_demande(d1, {"date_debut": timezone.make_aware(timezone.datetime(2027, 1, 12, 8, 30)), "duree_heures": 14}, chef)
        sd.formateur = f1
        sd.save(update_fields=["formateur"])
        fs.enregistrer_seance(sd, {"date": date(2027, 1, 12), "heure_debut": time(8, 30), "heure_fin": time(16, 30), "formateur": f1})
        fs.enregistrer_seance(sd, {"date": date(2027, 1, 13), "heure_debut": time(8, 30), "heure_fin": time(16, 30), "formateur": f1})
        d2 = fs.creer_demande({"origine": "ENTREPRISE", "entreprise": ents[0], "contact_nom": "Mme Aka (qualité)", "formation": fq, "intitule": "ISO/CEI 17025 pour l'équipe qualité",
                               "besoin": "Préparer l'audit d'accréditation prévu fin 2027.", "nombre_participants": 5, "periode_souhaitee": "1er trimestre 2027"}, assistant)
        fs.soumettre_demande(d2, assistant)
        fs.creer_demande({"origine": "INTERNE", "contact_nom": "Direction des Essais", "intitule": "Bonnes pratiques de laboratoire pour les nouveaux agents",
                          "besoin": "Formation interne d'une journée pour 10 agents recrutés en 2026.", "nombre_participants": 10}, assistant)
        d4 = fs.creer_demande({"origine": "PARTICULIER", "contact_nom": "M. Brou", "intitule": "Formation en soudure industrielle", "besoin": "Formation individuelle à la soudure."}, assistant)
        fs.soumettre_demande(d4, assistant)
        engine.decider(d4.instance_validation, chef, "REJETE", "Hors du champ de compétences du LANEMA : orienter vers un centre de formation professionnelle.")


    # ------------------------------------------------------------ Lot 3 : formateurs et experts
    def _intervenants(self, users):
        from datetime import date, timedelta
        from decimal import Decimal

        from dfir_formateurs import services as isv
        from dfir_formateurs.models import (AffectationIntervenant, CompetenceIntervenant, EvaluationIntervenant, ExperienceIntervenant, FormateurDFIR,
                                            Indisponibilite, QualificationIntervenant)
        from dfir_formations.models import SeanceSession
        from dfir_socle.models import Referentiel
        from referentiels.models import Tiers

        if FormateurDFIR.objects.filter(nom="Kacou").exists():
            return
        comp = lambda lib: Referentiel.objects.get(type_referentiel="COMPETENCE", libelle=lib)  # noqa: E731
        dom = lambda lib: Referentiel.objects.filter(type_referentiel__in=["DOMAINE_FORMATION", "DOMAINE_RECHERCHE"], libelle__startswith=lib).first()  # noqa: E731
        jour = timezone.localdate()
        chef, directeur = users["chef.formation.demo"], users["directeur.dfir.demo"]

        f1 = users["formateur.demo"].formateur_dfir
        f1.categorie, f1.titre, f1.specialite = "FORMATEUR", "Ingénieur métrologue", "Métrologie des masses et des températures"
        f1.biographie = "Douze ans au laboratoire d'étalonnage du LANEMA ; anime les formations de métrologie de base."
        f1.save()
        f1.domaines.add(dom("Métrologie"))
        for lib, n in [("Étalonnage des masses et balances", 4), ("Métrologie des températures", 3), ("Estimation des incertitudes de mesure", 3), ("Animation de formation", 3)]:
            CompetenceIntervenant.objects.create(intervenant=f1, competence=comp(lib), niveau=n)
        QualificationIntervenant.objects.create(intervenant=f1, type_qualification="DIPLOME", intitule="Diplôme d'ingénieur en génie électrique", organisme="INP-HB", date_obtention=date(2012, 7, 1))
        ExperienceIntervenant.objects.create(intervenant=f1, poste="Ingénieur métrologue", organisme="LANEMA", date_debut=date(2014, 3, 1))

        f2 = users["expert.demo"].formateur_dfir
        f2.categorie, f2.titre, f2.specialite = "FORMATEUR_EXPERT", "Responsable qualité, auditeur", "Accréditation ISO/CEI 17025"
        f2.save()
        f2.domaines.add(dom("Qualité"))
        for lib, n in [("Exigences ISO/CEI 17025", 4), ("Audit qualité", 4), ("Rédaction de rapports d'étude", 3)]:
            CompetenceIntervenant.objects.create(intervenant=f2, competence=comp(lib), niveau=n)
        QualificationIntervenant.objects.create(intervenant=f2, type_qualification="CERTIFICATION", intitule="Auditeur ISO/CEI 17025", organisme="Organisme de certification (démo)",
                                                date_obtention=date(2023, 1, 20), date_expiration=jour + timedelta(days=45))
        AffectationIntervenant.objects.create(intervenant=f2, type_activite="MISSION", libelle="Audit à blanc du laboratoire SIVOP Agro", reference="MA-DEMO-001", role="RESPONSABLE",
                                              date_debut=jour + timedelta(days=7), date_fin=jour + timedelta(days=9), bloquant=True, heures_prevues=24, cree_par=chef)
        Indisponibilite.objects.create(intervenant=f1, date_debut=date(jour.year, 12, 22), date_fin=date(jour.year, 12, 31), motif="CONGE", commentaire="Congés de fin d'année",
                                       saisi_par=users["formateur.demo"])

        tiers = Tiers.objects.filter(raison_sociale="Cabinet Kacou Conseil (démo)").first() or Tiers.objects.create(raison_sociale="Cabinet Kacou Conseil (démo)", type_tiers="FOURNISSEUR")
        k = FormateurDFIR.objects.create(type_intervenant="EXTERNE", categorie="FORMATEUR_EXPERT", nom="Kacou", prenom="Alain", email="a.kacou@exemple.ci", telephone="+225 07 00 00 00",
                                         organisme="Université Félix Houphouët-Boigny", titre="Maître de conférences en chimie analytique", specialite="Chimie analytique",
                                         tarif_horaire=Decimal("25000"), tiers=tiers)
        k.domaines.add(dom("Chimie"))
        for lib, n in [("Analyses physico-chimiques", 4), ("Estimation des incertitudes de mesure", 4), ("Ingénierie pédagogique", 3)]:
            CompetenceIntervenant.objects.create(intervenant=k, competence=comp(lib), niveau=n)
        QualificationIntervenant.objects.create(intervenant=k, type_qualification="DIPLOME", intitule="Doctorat en chimie analytique", organisme="Université FHB", date_obtention=date(2010, 6, 30))
        y = FormateurDFIR.objects.create(type_intervenant="EXTERNE", categorie="EXPERT", nom="Yéo", prenom="Awa", organisme="Consultante indépendante",
                                         titre="Experte en microbiologie alimentaire", specialite="Microbiologie")
        CompetenceIntervenant.objects.create(intervenant=y, competence=comp("Microbiologie alimentaire"), niveau=4)

        # M. Kacou a animé la 3e journée de la session de métrologie (séance émargée) et réalisé une étude
        seance = SeanceSession.objects.filter(session__formation__reference="DEMO-F-01").order_by("date").last()
        if seance:
            SeanceSession.objects.filter(pk=seance.pk).update(formateur=k)
        AffectationIntervenant.objects.create(intervenant=k, type_activite="ETUDE", libelle="Étude de la qualité des eaux de forage (analyses)", reference="PR-DEMO-001",
                                              role="EXPERT", date_debut=date(jour.year, 11, 3), date_fin=date(jour.year, 11, 21), bloquant=False, heures_prevues=12,
                                              heures_realisees=12, statut="REALISEE", cree_par=chef)
        EvaluationIntervenant.objects.create(intervenant=f1, session=seance.session if seance else None, maitrise=5, pedagogie=4, fiabilite=5,
                                             commentaire="Très bonne maîtrise, exercices pratiques appréciés.", evaluateur=chef)
        EvaluationIntervenant.objects.create(intervenant=k, maitrise=5, pedagogie=4, fiabilite=4, commentaire="Apport scientifique solide.", evaluateur=directeur)
        isv.preparer_vacation(k, date(jour.year, 10, 1), date(jour.year, 11, 30), chef)


    # ------------------------------------------------------------ Lot 6 : assistance technique
    def _assistance(self, users):
        from datetime import date, timedelta

        from dfir_assistance import services as asv
        from dfir_assistance.models import ActionAmelioration, DiagnosticMission, MissionAssistance
        from dfir_formateurs.models import FormateurDFIR
        from dfir_participants.models import ContactEntreprise, EntrepriseDFIR
        from dfir_socle.models import Referentiel

        if MissionAssistance.objects.filter(objet__startswith="Accompagnement à l'accréditation du laboratoire").exists():
            return
        assistant, resp, directeur = users["assistant.dfir.demo"], users["resp.assistance.demo"], users["directeur.dfir.demo"]
        jour = timezone.localdate()
        f2 = users["expert.demo"].formateur_dfir
        kacou = FormateurDFIR.objects.get(nom="Kacou")
        typ = lambda lib: Referentiel.objects.get(type_referentiel="CATEGORIE_PRESTATION", libelle=lib)  # noqa: E731
        sivop, ciments, energie = (EntrepriseDFIR.objects.get(nom=n) for n in ("SIVOP Agro", "Ciments du Sud", "Énergie Lagunaire"))
        for e, ville, mail_, tel in ((sivop, "Abidjan, Yopougon", "contact@sivop-agro.ci", "+225 27 23 00 00 01"), (ciments, "San Pedro", "info@cimentsdusud.ci", "+225 27 34 00 00 02"),
                                     (energie, "Abidjan, Vridi", "contact@energie-lagunaire.ci", "+225 27 21 00 00 03")):
            e.ville, e.email, e.telephone = ville, mail_, tel
            e.save()
        c_sivop = ContactEntreprise.objects.create(entreprise=sivop, nom="Mme Aka Brigitte", fonction="Responsable qualité", email="qualite@sivop-agro.ci", principal=True)
        c_ciments = ContactEntreprise.objects.create(entreprise=ciments, nom="M. Coulibaly Seydou", fonction="Chef du laboratoire de contrôle", email="labo@cimentsdusud.ci", principal=True)
        c_energie = ContactEntreprise.objects.create(entreprise=energie, nom="M. Kouadio Jean", fonction="Directeur technique", email="dt@energie-lagunaire.ci", principal=True)

        def valider(inst, *qui):
            for u in qui:
                engine.decider(inst, u, "APPROUVE")

        # 1. Mission terminée (septembre) : accréditation SIVOP
        d1 = asv.creer_demande({"entreprise": sivop, "contact": c_sivop, "type_prestation": typ("Accompagnement à l'accréditation"), "objet": "Accompagnement à l'accréditation ISO/CEI 17025",
                                "besoin": "Préparer le laboratoire de microbiologie à l'audit d'accréditation.", "lieu": "Abidjan, Yopougon", "qualification": "Faisable, 3 jours sur site.",
                                "expert_propose": f2, "faisable": True, "duree_estimee_jours": 3}, assistant)
        asv.soumettre_demande(d1, assistant)
        d1.refresh_from_db()
        valider(d1.instance_validation, resp, directeur)
        d1.refresh_from_db()
        m1 = asv.ouvrir_mission(d1, assistant, {"date_debut_prevue": date(jour.year, 9, 22), "date_fin_prevue": date(jour.year, 9, 24)})
        m1.objet, m1.moyens = "Accompagnement à l'accréditation du laboratoire de microbiologie", "Véhicule de service ; référentiel ISO/CEI 17025 ; grilles d'audit."
        m1.save()
        asv.ajouter_expert(m1, f2, "RESPONSABLE", 24, assistant)
        asv.ajouter_expert(m1, kacou, "EXPERT", 16, assistant)
        asv.soumettre_om(m1, assistant)
        m1.refresh_from_db()
        valider(m1.instance_om, resp, directeur)
        m1.refresh_from_db()
        asv.demarrer_mission(m1)
        m1.compte_rendu = "Visite des trois unités du laboratoire, entretiens avec les 6 techniciens, revue documentaire du système qualité."
        m1.save(update_fields=["compte_rendu"])
        DiagnosticMission.objects.create(mission=m1, date_diagnostic=date(jour.year, 9, 23), perimetre="Laboratoire de microbiologie", realise_par=users["expert.demo"],
                                         constats="Système documentaire en place ; traçabilité métrologique incomplète ; validation des méthodes non formalisée.",
                                         points_forts="Personnel qualifié et motivé ; locaux adaptés.", points_amelioration="Raccordement des thermomètres et étuves ; dossiers de validation.",
                                         recommandations="Raccorder les équipements critiques au LANEMA ; formaliser la validation de 4 méthodes ; former l'équipe aux incertitudes.")
        for i, (lib, ech, st, av, eff) in enumerate([("Raccorder les thermomètres et étuves au LANEMA", 30, "REALISEE", 100, "EFFICACE"),
                                                      ("Formaliser la validation des 4 méthodes accréditées", 90, "EN_COURS", 50, ""),
                                                      ("Former l'équipe à l'estimation des incertitudes", 60, "A_FAIRE", 0, "")], 1):
            ActionAmelioration.objects.create(mission=m1, intitule=lib, responsable="Mme Aka Brigitte", echeance=date(jour.year, 9, 24) + timedelta(days=ech), priorite=i,
                                              statut=st, avancement=av, efficacite=eff)
        asv.fin_terrain(m1)
        m1.synthese_rapport = "Laboratoire prêt à environ 70 %. Trois écarts majeurs à lever avant l'audit (traçabilité, validation des méthodes, incertitudes)."
        m1.save(update_fields=["synthese_rapport"])
        asv.soumettre_rapport(m1, users["expert.demo"])
        m1.refresh_from_db()
        valider(m1.instance_rapport, directeur)
        m1.refresh_from_db()
        asv.envoyer_enquete(m1)
        asv.repondre_enquete(m1.enquete, {"note_qualite": 5, "note_delais": 4, "note_expertise": 5, "note_globale": 5, "recommanderait": True,
                                          "commentaire": "Accompagnement très concret, experts disponibles."})
        tz = timezone.get_current_timezone()
        MissionAssistance.objects.filter(pk=m1.pk).update(date_demande=timezone.make_aware(timezone.datetime(jour.year, 9, 2, 9), tz),
                                                           date_debut=timezone.make_aware(timezone.datetime(jour.year, 9, 22, 8), tz),
                                                           date_fin=timezone.make_aware(timezone.datetime(jour.year, 10, 6, 17), tz))

        # 2. Mission en cours : diagnostic énergie (M. Kacou)
        m2 = MissionAssistance.objects.create(reference=asv._numero("MA", MissionAssistance, "reference"), entreprise=energie, contact=c_energie, statut="PREPARATION",
                                              objet="Diagnostic du laboratoire d'analyse des huiles", objectifs="Évaluer les méthodes d'analyse et l'organisation du laboratoire.",
                                              lieu="Abidjan, Vridi", date_debut_prevue=jour - timedelta(days=1), date_fin_prevue=jour + timedelta(days=1), chef_mission=kacou, cree_par=assistant)
        asv.ajouter_expert(m2, kacou, "RESPONSABLE", 20, assistant)
        asv.soumettre_om(m2, assistant)
        m2.refresh_from_db()
        valider(m2.instance_om, resp, directeur)
        m2.refresh_from_db()
        asv.demarrer_mission(m2)

        # 3. Mission planifiée (Ciments du Sud) et 4. mission en préparation issue d'une demande
        m3 = MissionAssistance.objects.create(reference=asv._numero("MA", MissionAssistance, "reference"), entreprise=ciments, contact=c_ciments, statut="PREPARATION",
                                              objet="Audit des essais sur ciments et bétons", objectifs="Vérifier la conformité des essais de résistance à la compression.",
                                              lieu="San Pedro", moyens="Véhicule tout-terrain ; presse étalonnée de référence.", date_debut_prevue=jour + timedelta(days=13),
                                              date_fin_prevue=jour + timedelta(days=15), chef_mission=f2, cree_par=assistant)
        asv.ajouter_expert(m3, f2, "RESPONSABLE", 24, assistant)
        asv.soumettre_om(m3, assistant)
        m3.refresh_from_db()
        valider(m3.instance_om, resp, directeur)
        d4 = asv.creer_demande({"entreprise": ciments, "contact": c_ciments, "type_prestation": typ("Diagnostic"), "objet": "Diagnostic de la chaîne de mesure des températures de cuisson",
                                "besoin": "Fiabiliser les mesures de température des fours.", "lieu": "San Pedro", "expert_propose": kacou, "faisable": True, "duree_estimee_jours": 2}, assistant)
        asv.soumettre_demande(d4, assistant)
        d4.refresh_from_db()
        valider(d4.instance_validation, resp, directeur)
        d4.refresh_from_db()
        asv.ouvrir_mission(d4, assistant, {"date_debut_prevue": date(jour.year + 1, 1, 20), "date_fin_prevue": date(jour.year + 1, 1, 21)})

        # Demandes : une en validation, une rejetée
        d5 = asv.creer_demande({"entreprise": sivop, "contact": c_sivop, "type_prestation": typ("Assistance technique"), "objet": "Mise en place d'un programme d'essais interlaboratoires",
                                "besoin": "Participer à des comparaisons interlaboratoires en microbiologie."}, assistant)
        asv.soumettre_demande(d5, assistant)
        d6 = asv.creer_demande({"entreprise": energie, "objet": "Maintenance des groupes électrogènes", "besoin": "Maintenance préventive du parc."}, assistant)
        asv.soumettre_demande(d6, assistant)
        d6.refresh_from_db()
        engine.decider(d6.instance_validation, resp, "REJETE", "Hors du champ de la métrologie et des essais : orienter vers un prestataire de maintenance.")


    # ------------------------------------------------------------ Lot 4 : recherche et études
    def _recherche(self, users):
        from datetime import date, timedelta

        from django.core.files.base import ContentFile

        from core.models import Direction
        from dfir_formateurs.models import AffectationIntervenant, FormateurDFIR
        from dfir_participants.models import EntrepriseDFIR
        from dfir_recherche import services as rsv
        from dfir_recherche.models import EtapeProjet, ProjetRecherche, PublicationScientifique, RapportRecherche, RecommandationRecherche
        from dfir_socle.models import Referentiel

        if ProjetRecherche.objects.filter(titre__startswith="Qualité des eaux de forage").exists():
            return
        jour = timezone.localdate()
        chef, directeur, charge = users["chef.recherche.demo"], users["directeur.dfir.demo"], users["charge.etudes.demo"]
        aicha = FormateurDFIR.objects.get_or_create(user=chef, defaults={"categorie": "EXPERT", "titre": "Chef de service Recherche et Innovation", "specialite": "Chimie analytique"})[0]
        fatou = FormateurDFIR.objects.get_or_create(user=charge, defaults={"categorie": "EXPERT", "titre": "Chargée d'études", "specialite": "Environnement et qualité de l'eau"})[0]
        kacou = FormateurDFIR.objects.get(nom="Kacou")
        f2 = users["expert.demo"].formateur_dfir
        dom = lambda lib: Referentiel.objects.get(type_referentiel="DOMAINE_RECHERCHE", libelle=lib)  # noqa: E731

        def valider(inst, *qui):
            for u in qui:
                engine.decider(inst, u, "APPROUVE")

        def pdf(nom):
            return ContentFile(b"%PDF-1.4\n% document de demonstration\n", name=nom)

        # 1. Projet de recherche en cours
        p1 = rsv.creer_projet({"titre": "Qualité des eaux de forage en zone périurbaine d'Abidjan", "type_projet": "RECHERCHE", "domaine": dom("Environnement"),
                               "problematique": "Les forages privés se multiplient sans contrôle de la qualité de l'eau ; les nitrates et la contamination bactérienne sont mal connus.",
                               "objectifs": "Cartographier la qualité de 60 forages ; identifier les sources de contamination ; proposer un protocole de surveillance.",
                               "methodologie": "Échantillonnage sur deux saisons, analyses physico-chimiques et microbiologiques au LANEMA, analyse statistique.",
                               "responsable": fatou, "partenaires": "Université Félix Houphouët-Boigny (UFR Sciences de la Terre)", "budget_previsionnel": 18500000,
                               "date_debut_prevue": date(jour.year, 3, 1), "date_fin_prevue": date(jour.year + 1, 6, 30)}, charge)
        rsv.soumettre_projet(p1, charge)
        p1.refresh_from_db()
        valider(p1.instance_validation, chef, directeur)
        p1.refresh_from_db()
        rsv.ajouter_membre(p1, kacou, "EXPERT", 60, charge)
        rsv.ajouter_membre(p1, aicha, "APPUI", 20, charge)
        AffectationIntervenant.objects.filter(intervenant=kacou, reference="PR-DEMO-001", projet__isnull=True).update(projet=p1, reference=p1.reference)
        etapes = [("Revue bibliographique et choix des sites", date(jour.year, 4, 15), False, "Liste des 60 forages", "VALIDEE", 100),
                  ("Campagne de prélèvements, saison sèche", date(jour.year, 6, 30), True, "60 échantillons", "VALIDEE", 100),
                  ("Analyses physico-chimiques et microbiologiques", jour - timedelta(days=12), False, "Résultats d'analyses", "EN_COURS", 60),
                  ("Campagne de prélèvements, saison des pluies", date(jour.year + 1, 1, 31), True, "60 échantillons", "A_FAIRE", 0),
                  ("Rapport final et protocole de surveillance", date(jour.year + 1, 6, 30), True, "Rapport final", "A_FAIRE", 0)]
        for i, (lib, fin, jalon, livrable, st, av) in enumerate(etapes, 1):
            e = EtapeProjet.objects.create(projet=p1, ordre=i, intitule=lib, date_fin_prevue=fin, jalon=jalon, livrable=livrable, avancement=av, statut="EN_COURS" if st == "VALIDEE" else st)
            if st == "VALIDEE":
                rsv.soumettre_etape(e, charge)
                rsv.decider_etape(e, chef, True, "Conforme au protocole")
        r1 = RapportRecherche.objects.create(projet=p1, titre="Rapport d'étape : saison sèche", type_rapport="INTERMEDIAIRE",
                                             resume="Nitrates au-dessus de 50 mg/L dans 14 forages sur 60 ; contamination fécale dans 9 forages.")
        rsv.deposer_version(r1, pdf("rapport-etape-v1.pdf"), charge, "Première version")
        rsv.deposer_version(r1, pdf("rapport-etape-v2.pdf"), charge, "Après relecture de l'équipe")
        rsv.soumettre_rapport(r1, charge)
        r1.refresh_from_db()
        valider(r1.instance_validation, chef, directeur)
        PublicationScientifique.objects.create(projet=p1, titre="Nitrates et contamination bactérienne des eaux de forage à Abidjan : premiers résultats",
                                               type_publication="COMMUNICATION", auteurs="Coulibaly F., Kacou A., Touré A.", support="Colloque international sur l'eau, Yamoussoukro",
                                               statut="SOUMISE", date_soumission=jour - timedelta(days=20))

        # 2. Étude technique achevée (Direction des Essais)
        essais = Direction.objects.filter(nom__startswith="Direction des Essais").first()
        p2 = rsv.creer_projet({"titre": "Fiabilité des presses d'essai de compression du laboratoire des matériaux", "type_projet": "ETUDE_TECHNIQUE", "domaine": dom("Matériaux"),
                               "demandeur_direction": essais, "besoin": "Écarts constatés entre les deux presses lors des essais de résistance des bétons.",
                               "objectifs": "Évaluer la justesse et la répétabilité des presses ; proposer des actions correctives.", "responsable": f2,
                               "date_debut_prevue": date(jour.year, 5, 1), "date_fin_prevue": date(jour.year, 8, 31)}, charge)
        rsv.soumettre_projet(p2, charge)
        p2.refresh_from_db()
        valider(p2.instance_validation, chef, directeur)
        p2.refresh_from_db()
        for i, (lib, fin) in enumerate([("Essais comparatifs sur éprouvettes étalons", date(jour.year, 6, 30)), ("Analyse des écarts", date(jour.year, 7, 31))], 1):
            e = EtapeProjet.objects.create(projet=p2, ordre=i, intitule=lib, date_fin_prevue=fin)
            rsv.soumettre_etape(e, charge)
            rsv.decider_etape(e, chef, True)
        r2 = RapportRecherche.objects.create(projet=p2, titre="Rapport final de l'étude des presses", type_rapport="FINAL",
                                             resume="La presse n° 2 présente un écart de justesse de 2,8 % ; recalage et étalonnage annuel recommandés.")
        rsv.deposer_version(r2, pdf("etude-presses-final.pdf"), charge)
        rsv.soumettre_rapport(r2, charge)
        r2.refresh_from_db()
        valider(r2.instance_validation, chef, directeur)
        RecommandationRecherche.objects.create(rapport=r2, description="Recaler la presse n° 2 et l'étalonner chaque année au LANEMA.", destinataire="Direction des Essais",
                                               appliquee=True, date_application=date(jour.year, 9, 15))
        RecommandationRecherche.objects.create(rapport=r2, description="Mettre en place une carte de contrôle avec éprouvettes de référence.", destinataire="Laboratoire des matériaux")
        p2.resultats = "Écart de justesse de 2,8 % sur la presse n° 2 ; répétabilité conforme sur les deux presses."
        p2.resultats_exploitables, p2.applications, p2.diffusion = "Protocole de vérification intermédiaire des presses.", "Laboratoires d'essais de matériaux.", "INTERNE"
        p2.save()
        rsv.cloturer_projet(p2)
        ProjetRecherche.objects.filter(pk=p2.pk).update(date_fin_reelle=date(jour.year, 9, 5))
        pub = PublicationScientifique.objects.create(projet=p2, titre="Vérification intermédiaire des presses d'essai de compression", type_publication="RAPPORT_TECHNIQUE",
                                                     auteurs="Bamba I., Coulibaly F.", support="Cahiers techniques du LANEMA", references="n° 12, p. 4-18", statut="ACCEPTEE")
        rsv.changer_statut_publication(pub, "PUBLIEE", date(jour.year, 10, 20))

        # 3. Étude pour une entreprise en validation, 4. proposition de projet
        ciments = EntrepriseDFIR.objects.get(nom="Ciments du Sud")
        p3 = rsv.creer_projet({"titre": "Durabilité des bétons en milieu marin à San Pedro", "type_projet": "ETUDE_ENTREPRISE", "domaine": dom("Matériaux"), "entreprise": ciments,
                               "besoin": "Dégradation précoce des ouvrages portuaires.", "objectifs": "Identifier les mécanismes de dégradation et recommander des formulations.",
                               "responsable": f2, "budget_previsionnel": 9500000, "date_debut_prevue": date(jour.year + 1, 2, 1), "date_fin_prevue": date(jour.year + 1, 9, 30)}, charge)
        rsv.soumettre_projet(p3, charge)
        rsv.creer_projet({"titre": "Métrologie des débitmètres d'eau potable", "type_projet": "RECHERCHE", "domaine": dom("Métrologie"),
                          "problematique": "Les compteurs d'eau ne sont pas vérifiés après installation.", "objectifs": "Concevoir un banc de vérification sur site.",
                          "budget_previsionnel": 25000000}, charge)


    # ------------------------------------------------------------ Lot 5 : innovation et transfert
    def _innovation(self, users):
        from datetime import date, timedelta

        from dfir_innovation import services as isv
        from dfir_innovation.models import BeneficiaireTransfert, EtapeInnovation, IdeeInnovation, Prototype, TestPrototype
        from dfir_participants.models import EntrepriseDFIR
        from dfir_socle.models import Referentiel

        if IdeeInnovation.objects.filter(titre__startswith="Étuves connectées").exists():
            return
        jour = timezone.localdate()
        chef, charge, directeur, assistant = users["chef.recherche.demo"], users["charge.etudes.demo"], users["directeur.dfir.demo"], users["assistant.dfir.demo"]
        f1 = users["formateur.demo"].formateur_dfir
        kacou = users["formateur.demo"].formateur_dfir.__class__.objects.get(nom="Kacou")
        # un agent d'une autre direction, s'il existe (la boîte à idées est ouverte à tous)
        externe = User.objects.filter(profile__direction__isnull=False).exclude(profile__direction=direction_dfir()).exclude(is_superuser=True).first() or assistant
        dom = lambda lib: Referentiel.objects.filter(type_referentiel__in=["DOMAINE_RECHERCHE", "DOMAINE_FORMATION"], libelle__startswith=lib).first()  # noqa: E731
        comp = lambda lib: Referentiel.objects.get(type_referentiel="COMPETENCE", libelle=lib)  # noqa: E731

        def evaluer(idee, user, notes, avis="RETENIR", commentaire=""):
            isv.evaluer_idee(idee, user, dict(zip(("pertinence", "faisabilite", "impact", "cout", "originalite"), notes), avis=avis, commentaire=commentaire))

        i1 = isv.deposer_idee({"titre": "Étuves connectées avec alertes SMS", "probleme": "Les températures des étuves sont relevées à la main deux fois par jour ; une dérive nocturne passe inaperçue.",
                               "description": "Équiper les étuves de sondes reliées à un petit boîtier qui enregistre en continu et envoie un SMS en cas de dérive.",
                               "benefices": "Moins d'essais à refaire, traçabilité continue exigée par l'accréditation.", "domaine": dom("Métrologie")}, users["formateur.demo"])
        evaluer(i1, charge, (5, 4, 5, 4, 4), commentaire="Fort impact qualité, coût modéré.")
        engine.decider(i1.instance_validation, chef, "APPROUVE")
        i1.refresh_from_db()
        i2 = isv.deposer_idee({"titre": "Prise de rendez-vous d'étalonnage en ligne", "probleme": "Les clients appellent pour réserver un créneau d'étalonnage.",
                               "description": "Un calendrier en ligne des créneaux disponibles par laboratoire, avec confirmation automatique."}, externe)
        evaluer(i2, charge, (4, 4, 3, 4, 3), "APPROFONDIR", "Vérifier l'articulation avec l'espace client existant.")
        i3 = isv.deposer_idee({"titre": "Recyclage des solvants usagés par distillation", "probleme": "Coût élevé des solvants et des déchets.",
                               "description": "Installer un distillateur pour régénérer l'acétone."}, assistant)
        evaluer(i3, charge, (3, 2, 3, 2, 3), "REJETER")
        engine.decider(i3.instance_validation, chef, "REJETE", "Volumes trop faibles et risque incendie : à revoir avec la HSE.")
        i4 = isv.deposer_idee({"titre": "Cartes de contrôle numériques pour les essais", "probleme": "Les cartes de contrôle sont tenues sur papier.",
                               "description": "Saisie des valeurs de contrôle dans e-services avec règles d'alerte de Westgard.", "domaine": dom("Qualité")}, charge)
        evaluer(i4, directeur, (5, 5, 4, 5, 3))
        engine.decider(i4.instance_validation, chef, "APPROUVE")

        p1 = isv.lancer_projet(i1, {"responsable": f1, "objectifs": "Prototype validé sur 3 étuves ; méthode de surveillance écrite ; déploiement au laboratoire de microbiologie.",
                                    "date_fin_prevue": jour + timedelta(days=60), "budget_previsionnel": 1800000}, chef)
        isv.ajouter_membre(p1, kacou, "EXPERT", 30, chef)
        for i, (lib, fin, av, st) in enumerate([("Choix des sondes et du boîtier", jour - timedelta(days=60), 100, "TERMINEE"), ("Prototype et tests", jour - timedelta(days=10), 100, "TERMINEE"),
                                                ("Déploiement sur 3 étuves", jour + timedelta(days=45), 40, "EN_COURS")], 1):
            EtapeInnovation.objects.create(projet=p1, ordre=i, intitule=lib, date_fin_prevue=fin, avancement=av, statut=st)
        v1 = isv.nouvelle_version_prototype(p1, "Boîtier d'acquisition", {"description": "Microcontrôleur, sonde PT100, module GSM."})
        TestPrototype.objects.create(prototype=v1, date_test=jour - timedelta(days=40), protocole="Comparaison à un thermomètre étalon à 37 °C pendant 24 h", resultats="Écart moyen 0,8 °C",
                                     conforme=False, realise_par=users["formateur.demo"])
        Prototype.objects.filter(pk=v1.pk).update(statut="ABANDONNE")
        v2 = isv.nouvelle_version_prototype(p1, "Boîtier d'acquisition", {"modifications": "Sonde recalibrée au LANEMA, correction logicielle de l'offset."})
        TestPrototype.objects.create(prototype=v2, date_test=jour - timedelta(days=15), protocole="Comparaison à un thermomètre étalon à 37 °C pendant 24 h", resultats="Écart moyen 0,1 °C ; alerte SMS reçue en 40 s",
                                     conforme=True, realise_par=users["formateur.demo"])
        isv.valider_prototype(v2, chef)
        m = p1.methodes.create(type_methode="METHODE", code="MET-INNO-01", titre="Surveillance continue des étuves", domaine_application="Laboratoires d'essais",
                               contenu="Principe : enregistrement toutes les 5 minutes.\nMode opératoire : installation, vérification mensuelle de la sonde.\nCritères : alerte si écart > 1 °C pendant 15 minutes.",
                               redige_par=users["formateur.demo"])
        isv.soumettre_methode(m)
        isv.decider_methode(m, chef, True)
        isv.mettre_en_oeuvre(p1, "Pilote sur les 3 étuves du laboratoire de microbiologie depuis novembre.", jour - timedelta(days=20))

        a1 = isv.creer_action({"intitule": "Transfert : surveillance continue des étuves", "objectifs": "Rendre les techniciens autonomes sur l'installation et la vérification des boîtiers.",
                               "public": "INTERNE", "projet": p1, "methode": m, "date_debut": jour - timedelta(days=18), "date_fin": jour - timedelta(days=17), "nombre_heures": 8}, chef)
        a1.competences.set([comp("Métrologie des températures")])
        a1.experts.set([f1])
        for nom_, avant, apres, app in [("Koné Adama", 1, 3, "APPLIQUEE"), ("Yao Brigitte", 2, 3, "APPLIQUEE"), ("Traoré Issa", 1, 2, "PARTIELLE"), ("N'Guessan Paul", 2, 2, "NON_EVALUEE")]:
            BeneficiaireTransfert.objects.create(action=a1, nom=nom_, fonction="Technicien de laboratoire", structure="Laboratoire de microbiologie", niveau_avant=avant, niveau_apres=apres,
                                                 application=app, date_evaluation_application=jour - timedelta(days=3) if app != "NON_EVALUEE" else None)
        isv.terminer_action(a1, "Bonne appropriation ; un technicien à accompagner sur la vérification mensuelle.")
        a2 = isv.creer_action({"intitule": "Transfert de la méthode de surveillance des étuves à SIVOP Agro", "public": "ENTREPRISE", "entreprise": EntrepriseDFIR.objects.get(nom="SIVOP Agro"),
                               "methode": m, "date_debut": jour + timedelta(days=20), "date_fin": jour + timedelta(days=21), "nombre_heures": 12}, chef)
        a2.experts.set([f1, kacou])


    # ------------------------------------------------------------ Lot 7 : partenariats
    def _partenariats(self, users):
        from datetime import date, timedelta

        from django.core.files.base import ContentFile

        from dfir_formations.models import SessionFormation
        from dfir_partenariats import services as psv
        from dfir_partenariats.models import Collaboration, ContactPartenaire, EngagementConvention, EvaluationPartenariat, Partenaire
        from dfir_recherche.models import ProjetRecherche, PublicationScientifique
        from dfir_socle.models import Referentiel

        if Partenaire.objects.filter(sigle="UFHB").exists():
            return
        dg = engine.titulaires("DG")
        if not dg:
            self.stdout.write("Partenariats : aucun compte Directeur général (lancer seed_finance_demo) - conventions non validées.")
        jour = timezone.localdate()
        directeur, assistant = users["directeur.dfir.demo"], users["assistant.dfir.demo"]
        cat = lambda lib: Referentiel.objects.get(type_referentiel="CATEGORIE_PARTENAIRE", libelle=lib)  # noqa: E731
        dom = lambda lib: Referentiel.objects.filter(type_referentiel="DOMAINE_RECHERCHE", libelle=lib).first()  # noqa: E731
        ufhb = Partenaire.objects.create(nom="Université Félix Houphouët-Boigny", sigle="UFHB", categorie=cat("Université"), ville="Abidjan", site_web="https://www.univ-fhb.edu.ci",
                                         description="UFR Sciences de la Terre et UFR Biosciences : stages, thèses, projets conjoints.", cree_par=assistant)
        ufhb.domaines.add(*[d for d in (dom("Environnement"), dom("Chimie analytique")) if d])
        csrs = Partenaire.objects.create(nom="Centre Suisse de Recherches Scientifiques en Côte d'Ivoire", sigle="CSRS", categorie=cat("Centre de recherche"), ville="Abidjan", cree_par=assistant)
        lne = Partenaire.objects.create(nom="Laboratoire National d'Essais du Burkina Faso", sigle="LNE-BF", categorie=cat("Laboratoire"), pays="Burkina Faso", ville="Ouagadougou", cree_par=assistant)
        onudi = Partenaire.objects.create(nom="Organisation des Nations unies pour le développement industriel", sigle="ONUDI", categorie=cat("Organisation internationale"),
                                          pays="Autriche", ville="Vienne", description="Programme régional d'infrastructure qualité.", cree_par=assistant)
        ContactPartenaire.objects.create(partenaire=ufhb, nom="Pr Kouassi Ange", fonction="Doyen de l'UFR Sciences de la Terre", email="doyen.ust@exemple.ci", principal=True)
        ContactPartenaire.objects.create(partenaire=onudi, nom="Mme Diallo Fatoumata", fonction="Chargée de programme Afrique de l'Ouest", email="f.diallo@exemple.org", principal=True)

        def convention(part, objet, typ, effet, echeance, engagements, valider=True, signer=True, **kw):
            c = psv.creer_convention({"partenaire": part, "objet": objet, "type_convention": typ, "date_effet": effet, "date_echeance": echeance,
                                      "signataire_lanema": "Directeur général du LANEMA", **kw}, assistant)
            for partie, desc, st in engagements:
                EngagementConvention.objects.create(convention=c, partie=partie, description=desc, statut=st)
            if not (valider and dg):
                return c
            psv.soumettre(c, assistant)
            c.refresh_from_db()
            engine.decider(c.instance_validation, directeur, "APPROUVE")
            engine.decider(c.instance_validation, dg[0], "APPROUVE")
            c.refresh_from_db()
            if signer:
                psv.enregistrer_signature(c, effet, ContentFile(b"%PDF-1.4\n", name=f"{c.numero}.pdf"))
                c.refresh_from_db()
            return c

        c1 = convention(ufhb, "Convention-cadre de coopération scientifique et d'accueil de stagiaires", "CADRE", jour - timedelta(days=3 * 365 - 60), jour + timedelta(days=60),
                        [("LANEMA", "Accueillir 6 stagiaires de master par an", "TENU"), ("LANEMA", "Ouvrir l'accès aux équipements d'analyse pour 2 thèses", "PARTIEL"),
                         ("PARTENAIRE", "Co-encadrer les doctorants", "TENU")], signataire_partenaire="Président de l'UFHB", preavis_jours=90)
        c2 = convention(csrs, "Accord spécifique : surveillance de la qualité des eaux", "SPECIFIQUE", date(jour.year - 1, 3, 1), date(jour.year + 2, 2, 28),
                        [("LANEMA", "Réaliser les analyses physico-chimiques", "A_TENIR"), ("PARTENAIRE", "Fournir les données épidémiologiques", "TENU")], montant=12000000)
        convention(onudi, "Protocole d'accord : renforcement de l'infrastructure qualité", "PROTOCOLE", jour + timedelta(days=30), jour + timedelta(days=30 + 3 * 365),
                   [("LANEMA", "Former 40 techniciens de laboratoires de la sous-région", "A_TENIR"), ("PARTENAIRE", "Financer les équipements de métrologie", "A_TENIR")], signer=False)
        convention(lne, "Comparaisons interlaboratoires en métrologie des masses", "SPECIFIQUE", jour + timedelta(days=90), None,
                   [("LANEMA", "Organiser une comparaison par an", "A_TENIR")], valider=False)

        p_eaux = ProjetRecherche.objects.filter(titre__startswith="Qualité des eaux de forage").first()
        k = Collaboration.objects.create(convention=c1, type_collaboration="PROJET_CONJOINT", intitule="Projet conjoint : qualité des eaux de forage", date_debut=date(jour.year, 3, 1),
                                         statut="EN_COURS", projet_recherche=p_eaux, cree_par=assistant)
        k.partenaires.set([ufhb])
        pub = PublicationScientifique.objects.filter(projet=p_eaux).first()
        k = Collaboration.objects.create(convention=c1, type_collaboration="PUBLICATION", intitule="Communication commune au colloque de Yamoussoukro", date_debut=jour - timedelta(days=20),
                                         statut="EN_COURS", publication=pub, cree_par=assistant)
        k.partenaires.set([ufhb])
        k = Collaboration.objects.create(convention=c2, type_collaboration="ATELIER", intitule="Atelier « Eau et santé » LANEMA-CSRS", date_debut=date(jour.year, 6, 12), lieu="Abidjan",
                                         statut="REALISEE", resultats="45 participants ; feuille de route commune sur la surveillance des forages.", cree_par=assistant)
        k.partenaires.set([csrs, ufhb])
        sess = SessionFormation.objects.filter(formation__reference="DEMO-F-03").first()
        k = Collaboration.objects.create(type_collaboration="FORMATION_COMMUNE", intitule="Module ISO/CEI 17025 co-animé avec le LNE-BF", date_debut=date(jour.year, 11, 27),
                                         statut="EN_COURS", session=sess, cree_par=assistant)
        k.partenaires.set([lne])
        k = Collaboration.objects.create(type_collaboration="ECHANGE_EXPERTS", intitule="Accueil d'un métrologue du LNE-BF (2 semaines)", date_debut=date(jour.year, 9, 1), date_fin=date(jour.year, 9, 12),
                                         statut="REALISEE", resultats="Procédure commune d'étalonnage des masses de classe F1.", cree_par=assistant)
        k.partenaires.set([lne])
        EvaluationPartenariat.objects.create(partenaire=ufhb, convention=c1, annee=jour.year, respect_engagements=4, qualite_collaboration=5, apports=4, visibilite=4,
                                             impact="2 thèses co-encadrées, 6 stagiaires accueillis, 1 communication commune.", recommandation="RENFORCER", evaluateur=directeur)


    # ------------------------------------------------------------ Lot 8 : ressources pédagogiques et LMS
    def _lms(self, users):
        from datetime import timedelta

        from django.core.files.base import ContentFile

        from dfir_elearning import services as lsv
        from dfir_elearning.models import ChoixQuestion, ClasseVirtuelle, FilForum, Lecon, ModuleCours, ProgressionLecon, QuestionQuiz, Quiz, RessourcePedagogique
        from dfir_formations.models import Formation, SessionFormation

        if RessourcePedagogique.objects.filter(code="SUP-17025-01").exists():
            return
        chef, formateur, expert = users["chef.formation.demo"], users["formateur.demo"], users["expert.demo"]
        f = Formation.objects.get(reference="DEMO-F-03")
        session = SessionFormation.objects.filter(formation=f).first()

        def ressource(code, titre, typ, fichier=None, url="", valider=True):
            r = RessourcePedagogique.objects.create(code=code, titre=titre, type_ressource=typ, auteur=formateur)
            r.formations.add(f)
            v = lsv.nouvelle_version(r, formateur, ContentFile(b"%PDF-1.4\n", name=f"{code}.pdf") if fichier else None, url)
            lsv.soumettre_version(v)
            if valider:
                lsv.decider_version(v, chef, True)
            return r

        r1 = ressource("SUP-17025-01", "Support : exigences de la norme ISO/CEI 17025", "SUPPORT", fichier=True)
        r2 = ressource("VID-17025-01", "Vidéo : la traçabilité métrologique en 10 minutes", "VIDEO", url="https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        r3 = ressource("GUI-17025-01", "Guide : rédiger une procédure de validation de méthode", "GUIDE", fichier=True)
        ressource("EXE-17025-01", "Exercice : calcul d'incertitude sur une pesée", "EXERCICE", fichier=True, valider=False)
        v2 = lsv.nouvelle_version(r1, formateur, ContentFile(b"%PDF-1.4\n", name="SUP-17025-01-v2.pdf"), commentaire="Ajout du chapitre 7.11 (données)")
        lsv.soumettre_version(v2)

        m1 = ModuleCours.objects.create(formation=f, ordre=1, titre="Exigences générales et structurelles")
        m2 = ModuleCours.objects.create(formation=f, ordre=2, titre="Ressources : personnel, équipements, traçabilité")
        m3 = ModuleCours.objects.create(formation=f, ordre=3, titre="Processus : méthodes, incertitudes, rapports")
        l1 = Lecon.objects.create(formation=f, module=m1, ordre=1, titre="Impartialité et confidentialité", type_contenu="TEXTE",
                                  texte_contenu="Le laboratoire identifie en continu les risques pour son impartialité...")
        l2 = Lecon.objects.create(formation=f, module=m1, ordre=2, titre="Support de cours", type_contenu="DOCUMENT", ressource=r1)
        l3 = Lecon.objects.create(formation=f, module=m2, ordre=1, titre="La traçabilité métrologique", type_contenu="VIDEO", ressource=r2, url_contenu="https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        Lecon.objects.create(formation=f, module=m3, ordre=1, titre="Valider une méthode d'essai", type_contenu="DOCUMENT", ressource=r3)
        q = Quiz.objects.create(formation=f, module=m2, ordre=1, titre="Quiz : traçabilité et équipements", seuil_reussite=60, tentatives_max=3,
                                consignes="Une ou plusieurs bonnes réponses selon les questions.")
        for i, (enonce, typ, pts, choix, expl) in enumerate([
            ("La traçabilité métrologique relie un résultat à une référence par une chaîne ininterrompue d'étalonnages.", "VRAI_FAUX", 1, [("Vrai", True), ("Faux", False)], ""),
            ("Quels éléments figurent sur un certificat d'étalonnage ?", "MULTIPLE", 2, [("Les résultats et leur incertitude", True), ("La traçabilité aux étalons", True), ("Le prix de la prestation", False)],
             "Le prix n'est jamais une exigence du certificat."),
            ("Qui peut utiliser un équipement critique ?", "UNIQUE", 1, [("Tout le personnel", False), ("Le personnel autorisé et formé", True), ("Le fournisseur", False)], "")], 1):
            qq = QuestionQuiz.objects.create(quiz=q, ordre=i, enonce=enonce, type_question=typ, points=pts, explication=expl)
            for j, (lib, ok) in enumerate(choix, 1):
                ChoixQuestion.objects.create(question=qq, ordre=j, libelle=lib, correct=ok)
        lsv.publier_quiz(q)

        # Apprenant de démonstration (compte de l'espace participant) inscrit à la session
        ins = session.inscriptions.filter(statut="INSCRIT").select_related("participant").first()
        p = ins.participant
        if not p.email:
            p.email = "apprenant.demo@exemple.ci"
        if not p.user_id:
            u = User.objects.filter(username="dfir_apprenant.demo").first() or User(username="dfir_apprenant.demo", email=p.email, first_name=p.prenom, last_name=p.nom)
            u.set_password(MOT_DE_PASSE)
            u.save()
            p.user = u
        p.save()
        for l in (l1, l2, l3):
            ProgressionLecon.objects.get_or_create(participant=p, lecon=l, defaults={"vu": True, "date_vu": timezone.now()})
        questions = list(q.questions.prefetch_related("choix"))
        bonnes = {str(x.pk): [c.pk for c in x.choix.all() if c.correct] for x in questions}
        premiere = {**bonnes, str(questions[1].pk): bonnes[str(questions[1].pk)][:1]}
        lsv.corriger(q, p, premiere)
        lsv.corriger(q, p, bonnes)

        fil = FilForum.objects.create(formation=f, type_fil="QUESTION", titre="Faut-il raccorder les thermomètres de contrôle ?", auteur=p.user)
        lsv.poster(fil, p.user, "Nos thermomètres servent seulement à vérifier les étuves : doivent-ils être étalonnés ?")
        rep = lsv.poster(fil, expert, "Oui : dès qu'un équipement influe sur la validité des résultats, il doit être étalonné ou vérifié, avec une traçabilité démontrée.")
        lsv.accepter_reponse(rep, p.user, False)
        annonce = FilForum.objects.create(formation=f, type_fil="ANNONCE", titre="Classe virtuelle de questions-réponses jeudi", auteur=chef, epingle=True)
        lsv.poster(annonce, chef, "Préparez vos questions sur le module 3 : le lien est envoyé par e-mail.")
        c = ClasseVirtuelle.objects.create(session=session, titre="Questions-réponses : module 3", date_debut=timezone.now() + timedelta(days=2), provider="GOOGLE_MEET",
                                           join_url="https://meet.google.com/abc-defg-hij", description="Validation des méthodes et incertitudes.")
        c.supports.add(r3)
        lsv.inviter(c)
        self.stdout.write(f"LMS : apprenant de démonstration {p.email} (mot de passe {MOT_DE_PASSE}) - espace /dfir/connexion")


    # ------------------------------------------------------------ Lot 9 : qualité
    def _qualite(self, users):
        from datetime import timedelta

        from dfir_formations.models import SessionFormation
        from dfir_qualite import services as qsv
        from dfir_qualite.models import ActionCAPA, CritereQuestionnaire, ExigenceQualite, Questionnaire, ReclamationDFIR, ReferentielQualite

        if Questionnaire.objects.filter(code="SAT-FORMATION").exists():
            return
        jour = timezone.localdate()
        qualite, chef, directeur, assistant = users["qualite.dfir.demo"], users["chef.formation.demo"], users["directeur.dfir.demo"], users["assistant.dfir.demo"]
        resp_assist = users["resp.assistance.demo"]

        q = Questionnaire.objects.create(code="SAT-FORMATION", titre="Satisfaction des participants (formation)", cible="FORMATION", cree_par=qualite,
                                         introduction="Votre avis nous aide à améliorer nos formations. Merci pour ces quelques minutes.")
        crits = [CritereQuestionnaire.objects.create(questionnaire=q, ordre=i, libelle=l, type_critere=t, echelle_max=5, obligatoire=o) for i, (l, t, o) in enumerate([
            ("Atteinte des objectifs annoncés", "ECHELLE", True), ("Qualité des supports", "ECHELLE", True), ("Maîtrise du formateur", "ECHELLE", True),
            ("Organisation (salle, horaires, convocation)", "ECHELLE", True), ("Recommanderiez-vous cette formation ?", "OUI_NON", True), ("Suggestions", "TEXTE", False)], 1)]
        Questionnaire.objects.create(code="SAT-MISSION", titre="Satisfaction des entreprises (assistance technique)", cible="MISSION", cree_par=qualite).criteres.create(
            libelle="Qualité de l'accompagnement", type_critere="ECHELLE", echelle_max=5)
        sess = SessionFormation.objects.filter(formation__reference="DEMO-F-01").first()
        e = qsv.creer_enquete({"questionnaire": q, "titre": "Fin de session : métrologie de base", "session": sess, "date_cloture": jour + timedelta(days=10)}, qualite)
        qsv.envoyer(e)
        for r, notes in zip(e.reponses.all(), [(5, 4, 5, 3, 1, "Plus d'exercices pratiques"), (4, 4, 5, 2, 1, "Convocation reçue trop tard"), (5, 5, 4, 4, 1, ""), (4, 3, 5, 3, 0, "Salle trop chaude")]):
            qsv.repondre(r, {"valeurs": {str(c.pk): v for c, v in zip(crits, notes) if v != ""}})

        # Réclamation fondée, traitée : NC clôturée après une première vérification inefficace
        r1 = qsv.enregistrer_reclamation({"objet": "Convocation reçue la veille de la formation", "description": "Nos techniciens ont reçu la convocation la veille au soir.",
                                          "canal": "EMAIL", "domaine": "FORMATION", "contact_nom": "Ciments du Sud (RH)", "contact_email": "rh@cimentsdusud.ci", "session": sess}, assistant)
        ReclamationDFIR.objects.filter(pk=r1.pk).update(date_reception=jour - timedelta(days=45))
        r1.refresh_from_db()
        qsv.qualifier(r1, True, "MOYENNE", chef, 10)
        qsv.repondre_reclamation(r1, "Convocations envoyées manuellement, sans délai fixé.", "Nous vous prions de nous excuser. Les convocations partent désormais 10 jours avant la session.",
                                 jour - timedelta(days=40))
        nc1 = qsv.ouvrir_nc({"origine": "RECLAMATION", "reclamation": r1, "domaine": "FORMATION", "description": "Convocations envoyées trop tard (réclamation Ciments du Sud).",
                             "gravite": "MINEURE", "date_detection": r1.date_reception, "responsable": chef}, qualite)
        qsv.cloturer_reclamation(r1)
        qsv.analyser(nc1, "Aucun délai d'envoi défini ; envoi manuel dépendant de la disponibilité de l'assistant.", "Appel téléphonique aux participants concernés.")
        a = qsv.ajouter_action(nc1, {"type_action": "CORRECTIVE", "description": "Fixer l'envoi des convocations à J-10 dans la procédure", "responsable": chef, "echeance": jour - timedelta(days=30)})
        qsv.realiser_action(a, "Procédure P-FOR-02 mise à jour", jour - timedelta(days=31))
        nc1.refresh_from_db()
        qsv.verifier(nc1, qualite, False, "Une convocation encore envoyée à J-3 en novembre.")
        a2 = qsv.ajouter_action(nc1, {"type_action": "PREVENTIVE", "description": "Envoi groupé des convocations depuis e-services (rappel automatique à J-12)", "responsable": assistant,
                                      "echeance": jour - timedelta(days=5)})
        qsv.realiser_action(a2, "Bouton « Envoyer par e-mail » utilisé systématiquement", jour - timedelta(days=6))
        nc1.refresh_from_db()
        qsv.verifier(nc1, qualite, True, "Toutes les convocations de décembre envoyées à J-10 ou plus tôt.")

        # Réclamation en traitement hors délai, et une réclamation à qualifier
        r2 = qsv.enregistrer_reclamation({"objet": "Rapport de mission non reçu", "description": "Le rapport de l'audit à blanc n'a pas été transmis.", "canal": "TELEPHONE",
                                          "domaine": "ASSISTANCE", "contact_nom": "Énergie Lagunaire"}, assistant)
        ReclamationDFIR.objects.filter(pk=r2.pk).update(date_reception=jour - timedelta(days=20))
        r2.refresh_from_db()
        qsv.qualifier(r2, True, "ELEVEE", resp_assist, 10)
        qsv.enregistrer_reclamation({"objet": "Salle trop chaude", "description": "La climatisation de la salle 2 ne fonctionnait pas.", "canal": "ENQUETE", "domaine": "FORMATION",
                                     "contact_nom": "Participant (enquête)"}, qualite)

        # Référentiels et contrôles (l'écart ouvre une NC)
        iso = ReferentielQualite.objects.create(code="ISO-9001", titre="ISO 9001:2015 - exigences applicables à la DFIR", version="2015")
        proc = ReferentielQualite.objects.create(code="PROC-DFIR", titre="Procédures internes de la DFIR", version="2026")
        for ref, liste in ((iso, [("§ 8.2.1", "Communication avec les clients", "FORMATION", "CONFORME"), ("§ 9.1.2", "Satisfaction du client", "FORMATION", "CONFORME"),
                                  ("§ 7.2", "Compétences des intervenants", "FORMATION", "ECART"), ("§ 10.2", "Non-conformités et actions correctives", "AUTRE", None)]),
                           (proc, [("P-FOR-02", "Convocation des participants à J-10", "FORMATION", "CONFORME"), ("P-AST-01", "Rapport de mission sous 15 jours", "ASSISTANCE", None)])):
            for refx, lib, dom, res in liste:
                x = ExigenceQualite.objects.create(referentiel=ref, reference=refx, libelle=lib, domaine=dom, responsable=chef if dom == "FORMATION" else resp_assist)
                if res:
                    qsv.enregistrer_controle(x, {"date_controle": jour - timedelta(days=15), "resultat": res,
                                                 "constat": "Deux formateurs externes sans justificatif de compétence à jour." if res == "ECART" else ""}, qualite)
        nc2 = ExigenceQualite.objects.get(reference="§ 7.2").controles.first().non_conformite
        qsv.analyser(nc2, "Pas de revue périodique des dossiers des intervenants externes.")
        qsv.ajouter_action(nc2, {"type_action": "CORRECTIVE", "description": "Compléter les dossiers des 2 formateurs (diplômes, certifications)", "responsable": chef, "echeance": jour - timedelta(days=2)})
        qsv.ajouter_action(nc2, {"type_action": "PREVENTIVE", "description": "Alerte d'expiration des certifications (répertoire des intervenants)", "responsable": qualite, "echeance": jour + timedelta(days=20)})

        # Propositions d'amélioration
        qsv.creer_proposition({"titre": "Climatisation de la salle 2 à réviser", "description": "Plusieurs participants signalent la chaleur.", "origine": "ENQUETE", "domaine": "FORMATION"}, assistant)
        p2 = qsv.creer_proposition({"titre": "Exercices pratiques supplémentaires en métrologie", "description": "Ajouter une demi-journée de manipulation.", "origine": "ENQUETE",
                                    "domaine": "FORMATION", "formation": sess.formation}, users["formateur.demo"])
        qsv.decider_proposition(p2, "RETENUE", responsable=users["formateur.demo"], echeance=jour + timedelta(days=60))
        p3 = qsv.creer_proposition({"titre": "Envoi groupé des convocations depuis e-services", "description": "Utiliser l'envoi automatique plutôt que des e-mails manuels.",
                                    "origine": "RECLAMATION", "domaine": "FORMATION", "formation": sess.formation}, chef)
        qsv.decider_proposition(p3, "RETENUE", responsable=assistant)
        qsv.decider_proposition(p3, "REALISEE", resultat="Plus aucune convocation tardive depuis novembre.")
        ActionCAPA.objects.filter(non_conformite=nc2, statut="A_FAIRE", echeance__lt=jour).update(statut="EN_COURS")


    # ------------------------------------------------------------ Lot 10 : suivi financier
    def _finances(self, users):
        from decimal import Decimal

        from dfir_assistance.models import MissionAssistance
        from dfir_finance import services as fsv
        from dfir_finance.models import LienFinancierDFIR
        from dfir_formations.models import SessionFormation
        from dfir_participants.models import EntrepriseDFIR
        from expenses import services as dep
        from referentiels.models import Tiers
        from revenue import services as rsv
        from revenue.models import Prestation, Tarif

        if LienFinancierDFIR.objects.exists():
            return
        daaf = User.objects.filter(username="daaf.demo").first()
        if daaf is None or not CircuitValidation.objects.filter(code="DEVIS_ACTIVITE").exists():
            self.stdout.write("Suivi financier : lancez seed_finance_demo (circuits et compte DAAF) puis relancez cette commande.")
            return
        jour = timezone.localdate()
        gest, directeur, dfir = users["gestionnaire.dfir.demo"], users["directeur.dfir.demo"], direction_dfir()
        for e in EntrepriseDFIR.objects.filter(tiers__isnull=True, nom__in=["SIVOP Agro", "Ciments du Sud", "Énergie Lagunaire"]):
            e.tiers = Tiers.objects.filter(raison_sociale=e.nom, type_tiers="CLIENT").first() or Tiers.objects.create(raison_sociale=e.nom, type_tiers="CLIENT", ville="Abidjan")
            e.save(update_fields=["tiers"])
        presta = next((p for p in Prestation.objects.filter(direction=dfir, actif=True) if p.tarif_a()), None)
        if presta is None:
            presta = Prestation.objects.create(libelle="Formation en métrologie", categorie="FORMATION", direction=dfir, unite="participant")
            Tarif.objects.create(prestation=presta, date_effet=jour - timedelta(days=200), montant_ht=Decimal("85000"), motif="Tarif de démonstration")
        ciments, sivop, energie = (EntrepriseDFIR.objects.get(nom=n) for n in ("Ciments du Sud", "SIVOP Agro", "Énergie Lagunaire"))

        def valider(d):
            fsv.agir_devis(d, gest, "soumettre")
            d.refresh_from_db()
            engine.decider(d.instance_validation, daaf, "APPROUVE")
            d.refresh_from_db()
            return d

        def accepter_et_emettre(d, echeance=None, pris_en_charge=True):
            for a in ("envoyer", "accepter"):
                fsv.agir_devis(d, gest, a)
                d.refresh_from_db()
            t = rsv.emettre_depuis_devis(d, daaf)
            if pris_en_charge:
                t.statut = "PRIS_EN_CHARGE"
            if echeance:
                t.date_emission, t.date_echeance = echeance - timedelta(days=30), echeance
            t.save()
            return t

        # 1. Session de métrologie : 4 participants de Ciments du Sud, devis accepté, titre pris en charge et acompte encaissé
        s1 = SessionFormation.objects.filter(formation__reference="DEMO-F-01").first()
        if s1:
            d1 = fsv.creer_devis(gest, "session", s1, tiers=ciments.tiers, lignes=[{"prestation": presta.pk, "quantite": 4, "remise_pct": 10}], objet="Formation Métrologie de base : 4 participants")
            t1 = accepter_et_emettre(valider(d1), echeance=jour + timedelta(days=20))
            t1.acompte_autorise = True
            t1.save(update_fields=["acompte_autorise"])
            rsv.encaisser(t1, daaf, montant=(t1.montant_ttc * Decimal("0.6")).quantize(Decimal("1")), jour=jour - timedelta(days=3), reference="VIR-0412")
            for dossier_type, objet, montant, part in (("ACHAT", "Consommables et supports des travaux pratiques", 55000, 100), ("FONCTIONNEMENT", "Pauses-café et déjeuners de la session", 90000, 100)):
                d = dep.creer_dossier(gest, type_depense=dossier_type, objet=objet, description=objet, justification="Session de formation DFIR", montant_estime=Decimal(montant), direction=dfir)
                d.statut, d.montant_engage, d.engage_le = "ENGAGE", Decimal(montant), jour - timedelta(days=10)
                d.save()
                fsv.rattacher(gest, "session", s1, dossier=d, part_pct=part)
        # 2. Mission d'assistance : devis accepté, titre échu depuis 40 jours, frais de mission engagés
        m1 = MissionAssistance.objects.filter(entreprise=sivop).order_by("id").first()
        if m1:
            d2 = fsv.creer_devis(gest, "mission", m1, lignes=[{"libelle": "Audit à blanc du laboratoire (3 jours-expert)", "quantite": 3, "prix_unitaire_ht": 450000},
                                                              {"libelle": "Rapport d'audit et plan d'amélioration", "quantite": 1, "prix_unitaire_ht": 250000}], objet="Audit à blanc ISO/CEI 17025 : SIVOP Agro")
            accepter_et_emettre(valider(d2), echeance=jour - timedelta(days=40))
            frais = dep.creer_dossier(gest, type_depense="MISSION", objet="Frais de mission : audit à blanc SIVOP Agro", description="Transport et hébergement de 2 experts", justification="Mission d'assistance",
                                      montant_estime=Decimal("180000"), direction=dfir)
            frais.statut, frais.montant_engage, frais.engage_le = "ENGAGE", Decimal("165000"), jour - timedelta(days=15)
            frais.save()
            m1.dossier_frais = frais
            m1.save(update_fields=["dossier_frais"])
        # 3. Devis en validation à la DAAF, et brouillon
        s3 = SessionFormation.objects.filter(formation__reference="DEMO-F-03").first()
        if s3:
            d3 = fsv.creer_devis(gest, "session", s3, tiers=energie.tiers, lignes=[{"prestation": presta.pk, "quantite": 6}], objet="Préparation ISO/CEI 17025 : 6 participants")
            fsv.agir_devis(d3, gest, "soumettre")
        m2 = MissionAssistance.objects.filter(entreprise=energie).order_by("id").first()
        if m2:
            fsv.creer_devis(gest, "mission", m2, lignes=[{"libelle": "Diagnostic du système de management", "quantite": 2, "prix_unitaire_ht": 400000}], objet="Diagnostic qualité : Énergie Lagunaire")
        # 4. Propositions de tarif : l'une attend la DAAF, l'autre a été rejetée par le directeur
        p1 = fsv.proposer_tarif(gest, {"prestation": presta, "montant_ht": presta.tarif_a() * Decimal("1.1"), "date_effet": jour + timedelta(days=30),
                                       "justification": "Hausse des tarifs des intervenants externes (revue annuelle)."}, None)
        engine.decider(p1.instance_validation, directeur, "APPROUVE", "D'accord, à valider par la DAAF.")
        p2 = fsv.proposer_tarif(gest, {"nouvelle_prestation": "Étude de faisabilité technique", "categorie": "AUTRE", "unite": "étude", "montant_ht": 600000,
                                       "date_effet": jour + timedelta(days=30), "justification": "Nouvelle prestation demandée par plusieurs entreprises."}, None)
        engine.decider(p2.instance_validation, directeur, "REJETE", "À chiffrer d'abord sur la base d'un coût de revient.")


    # ------------------------------------------------------------ Lot 11 : documents (GED)
    def _documents(self, users):
        import io

        from django.contrib.contenttypes.models import ContentType
        from django.core.files.base import ContentFile
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas

        from core.models import CategorieDocument, Document, DocumentLog, DocumentVersion
        from dfir_assistance.models import MissionAssistance
        from dfir_formations.models import Formation
        from dfir_partenariats.models import ConventionPartenariat
        from dfir_socle import ged

        if Document.objects.filter(titre__startswith="Programme de formation : Métrologie").exists():
            return
        ged.mettre_en_place_categories()

        def pdf(titre, lignes):
            buf = io.BytesIO()
            c = canvas.Canvas(buf, pagesize=A4)
            c.setFont("Helvetica-Bold", 16)
            c.drawString(60, 780, titre[:70])
            c.setFont("Helvetica", 11)
            y = 740
            for l in lignes:
                c.drawString(60, y, l[:95])
                y -= 20
            c.drawString(60, 60, "Document de démonstration - DFIR - LANEMA")
            c.save()
            return buf.getvalue()

        def cat(*chemin):
            c = None
            for nom in chemin:
                c = CategorieDocument.objects.get(nom=nom, parent=c or ged.racine())
            return c

        def doc(user, titre, chemin, conf="interne", statut="brouillon", dossier=None, lignes=(), versions=1, mots=""):
            d = Document.objects.create(titre=titre, categorie=cat(*chemin), auteur=user, confidentialite=conf, mots_cles=mots, type_fichier="pdf",
                                        date_document=timezone.localdate() - timedelta(days=12),
                                        fichier=ContentFile(pdf(titre, list(lignes) + ["Version 1"]), name=f"{titre[:40].replace(' ', '_').replace(':', '')}.pdf"),
                                        **({"content_type": ContentType.objects.get_for_model(dossier), "object_id": dossier.pk} if dossier else {}))
            DocumentLog.objects.create(document=d, utilisateur=user, action="creation", details="Document de démonstration")
            for v in range(2, versions + 1):
                DocumentVersion.objects.get_or_create(document=d, numero_version=d.version, defaults={"fichier": d.fichier, "hash_sha256": d.hash_sha256, "auteur": user,
                                                                                                    "taille_fichier": d.taille_fichier})
                d.fichier = ContentFile(pdf(titre, list(lignes) + [f"Version {v}"]), name=f"{titre[:40].replace(' ', '_').replace(':', '')}-v{v}.pdf")
                d.hash_sha256, d.version = "", v
                d.save()
                DocumentVersion.objects.create(document=d, numero_version=v, fichier=d.fichier, auteur=user, commentaire="Mise à jour après retour d'expérience")
            if statut != "brouillon":
                Document.objects.filter(pk=d.pk).update(statut=statut)
            return d

        chef, directeur, qualite, resp, formateur = (users[k] for k in ("chef.formation.demo", "directeur.dfir.demo", "qualite.dfir.demo", "resp.assistance.demo", "formateur.demo"))
        f1 = Formation.objects.filter(reference="DEMO-F-01").first()
        m1 = MissionAssistance.objects.order_by("id").first()
        conv = ConventionPartenariat.objects.order_by("id").first()
        if f1:
            doc(chef, "Programme de formation : Métrologie de base", ("Formation", "Programmes de formation"), "public", "diffuse", f1,
                ["Durée : 21 heures sur 3 jours", "J1 : vocabulaire, unités SI, traçabilité", "J2 : étalonnage et vérification", "J3 : incertitudes et évaluation"], 2, "métrologie, programme")
            doc(chef, "Support de cours : estimation des incertitudes", ("Formation", "Supports pédagogiques"), "interne", "valide", f1,
                ["Chapitre 3 : composition des incertitudes", "Exercices corrigés"], 3, "incertitudes, support")
        if m1:
            doc(resp, "Ordre de mission : audit à blanc", ("Assistance technique", "Ordres de mission"), "interne", "valide", m1,
                ["Mission : " + (m1.objet or m1.reference), "Équipe : 2 experts", "Durée prévue : 3 jours"], 1, "ordre de mission")
            doc(resp, "Compte rendu de terrain : constats préliminaires", ("Assistance technique", "Comptes rendus de mission"), "confidentiel", "en_validation", m1,
                ["Constats sur le système de management du laboratoire", "Écarts relevés : 7 (dont 2 majeurs)"], 1, "constats, confidentiel")
        if conv:
            doc(directeur, "Convention-cadre signée", ("Partenariats", "Conventions"), "confidentiel", "signe", conv,
                ["Objet : " + conv.objet, "Signée par les deux parties"], 1, "convention, partenariat")
        doc(qualite, "Procédure P-FOR-02 : convocation des participants à J-10", ("Qualité", "Procédures"), "interne", "diffuse", None,
            ["Objet : fixer l'envoi des convocations", "Responsable : chef du service Formation"], 2, "procédure, convocation")
        doc(directeur, "Note de cadrage du plan de formation 2027", ("Pilotage", "Notes et décisions"), "confidentiel", "brouillon", None,
            ["Orientations stratégiques de la DFIR", "À arrêter avec la Direction générale"], 1, "plan 2027")
        doc(chef, "Modèle d'attestation de formation", ("Formation", "Attestations et certificats"), "public", "diffuse", None,
            ["Modèle utilisé pour les formations certifiantes"], 1, "attestation, modèle")
        doc(formateur, "Fiche de présentation du formateur", ("Formateurs et experts", "Dossiers des intervenants"), "interne", "brouillon", None,
                ["Parcours et domaines d'intervention"], 1, "formateur")
        archive = doc(qualite, "Rapport d'audit interne 2025", ("Qualité", "Rapports d'audit"), "interne", "diffuse", None, ["Audit interne annuel de la DFIR"], 1, "audit")
        from core.models import CertificatArchivage

        Document.objects.filter(pk=archive.pk).update(statut="archive", archive_le=timezone.now() - timedelta(days=40), archive_par=directeur, duree_conservation_ans=10,
                                                      date_destruction_prevue=timezone.localdate().replace(year=timezone.localdate().year + 10))
        CertificatArchivage.objects.get_or_create(document=archive, defaults={"numero_certificat": "CERT-DEMO-DFIR-0001", "hash_sha256": archive.hash_sha256, "auteur": directeur,
                                                                              "metadata": {"titre": archive.titre, "demonstration": True}})


    # ------------------------------------------------------------ Lot 12 : pilotage et portail des entreprises
    def _pilotage_et_portail(self, users):
        from dfir_assistance.models import EnqueteSatisfaction, MissionAssistance
        from dfir_participants.models import ContactEntreprise, EntrepriseDFIR
        from dfir_pilotage import rapports, services as psv
        from dfir_pilotage.models import CleApiExterne, ObjectifAnnuel
        from dfir_portail import services as por
        from dfir_portail.models import CompteEntreprise
        from core.models import Document
        from revenue.models import Devis

        if ObjectifAnnuel.objects.exists():
            return
        directeur, assistant = users["directeur.dfir.demo"], users["assistant.dfir.demo"]
        annee = timezone.localdate().year
        for code, cible, note in (("nombre_sessions_realisees", 6, "Plan de formation de l'année"), ("taux_assiduite", 85, ""), ("taux_satisfaction_apprenants", 85, ""),
                                  ("nombre_participants_certifies", 40, ""), ("nombre_missions", 8, "Assistance technique aux entreprises"), ("taux_recouvrement", 70, "Recouvrement des recettes"),
                                  ("chiffre_affaires_formations", 5000000, ""), ("nombre_reclamations", 5, "Plafond annuel")):
            psv.definir_objectif(directeur, annee, code, cible, note)
        CleApiExterne.generer("SIRH du LANEMA (démonstration)", ["intervenants", "sessions"], directeur)
        # Rapport trimestriel archivé dans la GED
        trimestre = (timezone.localdate().month - 1) // 3 + 1
        rapports.archiver(directeur, rapports.construire(directeur, "trimestriel", annee, trimestre, "service", "Service Formation"))

        # Portail : un accès actif pour Ciments du Sud, avec devis, document, attestations et une enquête à remplir
        ciments = EntrepriseDFIR.objects.filter(nom="Ciments du Sud").first()
        if ciments is None:
            return
        contact = ContactEntreprise.objects.filter(entreprise=ciments).first() or ContactEntreprise.objects.create(entreprise=ciments, nom="Mme Diomandé", fonction="Responsable qualité",
                                                                                                                  email="contact.ciments.demo@exemple.ci", principal=True)
        compte = CompteEntreprise.objects.filter(entreprise=ciments).first()
        if compte is None:
            compte = por.inviter(assistant, ciments, "Estelle Diomandé", "contact.ciments.demo@exemple.ci", contact)
            compte.user.set_password(MOT_DE_PASSE)
            compte.user.save()
        devis = Devis.objects.filter(tiers=ciments.tiers, statut__in=por.DEVIS_VISIBLES).first() if ciments.tiers_id else None
        if devis:
            por.partager(assistant, ciments, devis=devis, message="Suite à notre échange du mois dernier")
        doc = Document.objects.filter(titre__startswith="Programme de formation : Métrologie").first()
        if doc:
            por.partager(assistant, ciments, document=doc)
        m = MissionAssistance.objects.filter(entreprise=ciments).first()
        if m and not hasattr(m, "enquete"):
            EnqueteSatisfaction.objects.create(mission=m, envoyee_le=timezone.now() - timedelta(days=3), destinataire=compte.user.email)
        por.demander_formation(compte, {"intitule": "Étalonnage des instruments de pesage", "besoin": "Former 6 techniciens du laboratoire de contrôle qualité au raccordement des balances.",
                                        "nombre_participants": 6, "lieu_souhaite": "SITE_CLIENT", "periode_souhaitee": "Premier trimestre 2027"})
        por.demander_assistance(compte, {"objet": "Préparation à l'accréditation du laboratoire", "besoin": "Nous souhaitons un diagnostic de notre système qualité avant la demande d'accréditation.",
                                         "lieu": "San Pedro", "delai_souhaite": "Avant la fin du premier semestre 2027"})
