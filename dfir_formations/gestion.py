"""API du Lot 2 DFIR (/api/dfir/formations/gestion/). Droits : matrice DFIR, module FORMATIONS
(1 consultation, 2 saisie, 3 validation). Un formateur émarge et note les sessions auxquelles il intervient."""
from django.core.mail import EmailMessage
from django.db.models import Count, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import mixins, permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_elearning.models import CertificatFormation
from dfir_participants.models import EntrepriseDFIR, ParticipantDFIR
from dfir_socle import services as socle
from dfir_socle.views import droit
from workflow.audit import AuditMixin, journaliser

from . import documents, services
from .models import (DemandeFormation, Formation, InscriptionParticipant, LignePlanFormation, PlanFormation, SeanceSession,
                     SessionFormation)

MODULE = "FORMATIONS"
Lecture = droit(MODULE, 1, 2)


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _exiger(request, niveau_min):
    if not socle.peut(request.user, MODULE, niveau_min):
        raise PermissionDenied("Droits insuffisants sur le module Formations.")


def _exiger_directeur(request):
    if not (socle.fonctions_de(request.user) & {"DFIR_DIRECTEUR", "DFIR_ADMIN"}):
        raise PermissionDenied("Le plan annuel est validé par le directeur de la DFIR.")


def _pdf(contenu, nom, inline=True):
    r = HttpResponse(contenu, content_type="application/pdf")
    r["Content-Disposition"] = f'{"inline" if inline else "attachment"}; filename="{nom}"'
    return r


def intervenant_seul(user):
    """Intervenant (fiche formateur) sans droit sur le module : il ne voit que les sessions où il intervient."""
    return not socle.peut(user, MODULE, 1) and getattr(user, "formateur_dfir", None) is not None


def _mes_sessions(qs, user, prefixe=""):
    f = getattr(user, "formateur_dfir", None)
    if f is None:
        return qs.none()
    return qs.filter(Q(**{f"{prefixe}formateur": f}) | Q(**{f"{prefixe}formateurs_associes": f}) | Q(**{f"{prefixe}seances__formateur": f})).distinct()


class LectureOuFormateur(permissions.BasePermission):
    """Niveau 1 sur le module, ou intervenant (fiche formateur) limité à ses sessions. Écritures contrôlées dans les vues."""

    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (socle.peut(u, MODULE, 1) or intervenant_seul(u)))


def _peut_animer(request, session):
    if socle.peut(request.user, MODULE, 2) or services.est_formateur_de(request.user, session):
        return
    raise PermissionDenied("Réservé au service Formation et aux formateurs de la session.")


# ====================================================================== Catalogue
class FormationCatalogueSerializer(serializers.ModelSerializer):
    domaine_libelle = serializers.CharField(source="domaine.libelle", read_only=True, default=None)
    prestation_libelle = serializers.CharField(source="prestation.libelle", read_only=True, default=None)
    tarif_ht = serializers.SerializerMethodField()
    nb_sessions = serializers.IntegerField(read_only=True, default=0)
    type_libelle = serializers.CharField(source="get_type_formation_display", read_only=True)
    modalite_libelle = serializers.CharField(source="get_modalite_display", read_only=True)

    class Meta:
        model = Formation
        fields = ["id", "reference", "titre", "type_formation", "type_libelle", "modalite", "modalite_libelle", "certifiante", "duree_heures", "domaine", "domaine_libelle",
                  "objectifs", "prerequis", "programme", "public_cible", "prestation", "prestation_libelle", "tarif_ht", "note_reussite", "assiduite_min", "actif",
                  "nb_sessions", "date_creation"]
        read_only_fields = ["date_creation"]

    def get_tarif_ht(self, o):
        return o.prestation.tarif_a() if o.prestation_id else None

    def validate_note_reussite(self, v):
        if v is not None and not (0 <= v <= 20):
            raise serializers.ValidationError("Note sur 20.")
        return v

    def validate_assiduite_min(self, v):
        if v is not None and v > 100:
            raise serializers.ValidationError("Pourcentage entre 0 et 100.")
        return v


class FormationCatalogueViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = FormationCatalogueSerializer
    permission_classes = [droit(MODULE, 1, 2)]

    def get_queryset(self):
        qs = Formation.objects.select_related("domaine", "prestation").annotate(nb_sessions=Count("sessions"))
        p = self.request.query_params
        if p.get("actif") == "1":
            qs = qs.filter(actif=True)
        if p.get("domaine"):
            qs = qs.filter(domaine_id=p["domaine"])
        if p.get("search"):
            qs = qs.filter(Q(titre__icontains=p["search"]) | Q(reference__icontains=p["search"]))
        return qs

    def destroy(self, request, *args, **kwargs):
        f = self.get_object()
        if f.sessions.exists() or f.demandes.exists():
            raise ValidationError({"detail": "Formation déjà utilisée : la désactiver plutôt que la supprimer."})
        return super().destroy(request, *args, **kwargs)


# ====================================================================== Demandes
class DemandeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    origine_libelle = serializers.CharField(source="get_origine_display", read_only=True)
    lieu_libelle = serializers.CharField(source="get_lieu_souhaite_display", read_only=True)
    entreprise_nom = serializers.CharField(source="entreprise.nom", read_only=True, default=None)
    formation_titre = serializers.CharField(source="formation.titre", read_only=True, default=None)
    responsable_nom = serializers.SerializerMethodField()
    cree_par_nom = serializers.SerializerMethodField()
    validation = serializers.SerializerMethodField()
    sessions = serializers.SerializerMethodField()

    class Meta:
        model = DemandeFormation
        fields = ["id", "numero", "origine", "origine_libelle", "entreprise", "entreprise_nom", "contact_nom", "contact_email", "contact_telephone", "formation", "formation_titre",
                  "intitule", "besoin", "nombre_participants", "periode_souhaitee", "lieu_souhaite", "lieu_libelle", "responsable", "responsable_nom", "analyse", "faisable",
                  "programme_propose", "statut", "statut_libelle", "motif", "validation", "sessions", "cree_par_nom", "created_at"]
        read_only_fields = ["numero", "statut", "motif", "created_at"]

    def get_responsable_nom(self, o):
        return _nom(o.responsable)

    def get_cree_par_nom(self, o):
        return _nom(o.cree_par)

    def get_validation(self, o):
        i = o.instance_validation
        if i is None:
            return None
        from workflow import engine

        e = engine.etape_courante(i) if i.statut == "EN_COURS" else None
        return {"id": i.pk, "statut": i.statut, "etape": e.libelle if e else None,
                "historique": [{"etape": a.etape.libelle if a.etape else "", "acteur": _nom(a.acteur), "decision": a.decision, "commentaire": a.commentaire, "date": a.created_at}
                               for a in i.actions.select_related("etape", "acteur").order_by("created_at")]}

    def get_sessions(self, o):
        return [{"id": s.pk, "code": s.code, "statut": s.statut, "date_debut": s.date_debut} for s in o.sessions.all()]

    def validate(self, attrs):
        if attrs.get("origine", getattr(self.instance, "origine", "")) == "ENTREPRISE" and not attrs.get("entreprise", getattr(self.instance, "entreprise", None)):
            raise serializers.ValidationError({"entreprise": "Entreprise obligatoire pour une demande d'entreprise."})
        return attrs


CHAMPS_ANALYSE = {"responsable", "analyse", "faisable", "programme_propose"}


class DemandeViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = DemandeSerializer
    permission_classes = [droit(MODULE, 1, 2)]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = DemandeFormation.objects.select_related("entreprise", "formation", "responsable", "cree_par", "instance_validation").prefetch_related("sessions")
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("search"):
            qs = qs.filter(Q(intitule__icontains=p["search"]) | Q(numero__icontains=p["search"]) | Q(contact_nom__icontains=p["search"]) | Q(entreprise__nom__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        serializer.instance = services.creer_demande(serializer.validated_data, self.request.user)

    def perform_update(self, serializer):
        d = serializer.instance
        champs = set(serializer.validated_data)
        if d.statut == "EN_VALIDATION" and not champs <= CHAMPS_ANALYSE:
            raise ValidationError({"detail": "Demande en validation : seule l'analyse (responsable, analyse, faisabilité, programme) peut être complétée."})
        if d.statut not in ("BROUILLON", "EN_VALIDATION"):
            raise ValidationError({"detail": "Demande close : non modifiable."})
        serializer.save()

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        d = services.soumettre_demande(self.get_object(), request.user, request)
        return Response(self.get_serializer(d).data)

    @action(detail=True, methods=["post"])
    def planifier(self, request, pk=None):
        d = self.get_object()
        s = services.planifier_demande(d, request.data, request.user)
        journaliser(request, "CREATE", s, changements={"demande": d.numero})
        return Response({"session": s.pk, "code": s.code})

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        d = self.get_object()
        if d.statut not in ("BROUILLON", "VALIDEE"):
            raise ValidationError({"detail": "Seule une demande en brouillon ou validée non planifiée peut être annulée."})
        d.statut, d.motif = "ANNULEE", (request.data.get("motif") or "")[:2000]
        d.save(update_fields=["statut", "motif", "updated_at"])
        journaliser(request, "UPDATE", d, changements={"statut": "ANNULEE"})
        return Response(self.get_serializer(d).data)


# ====================================================================== Sessions
class SeanceSerializer(serializers.ModelSerializer):
    salle_nom = serializers.CharField(source="salle.nom", read_only=True, default=None)
    formateur_nom = serializers.SerializerMethodField()
    nb_presents = serializers.SerializerMethodField()
    emargee = serializers.SerializerMethodField()

    class Meta:
        model = SeanceSession
        fields = ["id", "session", "date", "heure_debut", "heure_fin", "intitule", "formateur", "formateur_nom", "salle", "salle_nom", "emargement_clos", "emargee", "nb_presents"]
        read_only_fields = ["session", "emargement_clos"]

    def get_formateur_nom(self, o):
        return o.formateur.nom_complet if o.formateur else None

    def get_nb_presents(self, o):
        return o.emargements.filter(present=True).count()

    def get_emargee(self, o):
        return o.emargements.exists()


class InscriptionGestionSerializer(serializers.ModelSerializer):
    participant_nom = serializers.CharField(source="participant.__str__", read_only=True)
    participant_email = serializers.CharField(source="participant.email", read_only=True)
    entreprise_nom = serializers.SerializerMethodField()
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    assiduite = serializers.SerializerMethodField()
    progression = serializers.SerializerMethodField()
    document = serializers.SerializerMethodField()
    eligibilite = serializers.SerializerMethodField()

    class Meta:
        model = InscriptionParticipant
        fields = ["id", "participant", "participant_nom", "participant_email", "entreprise_nom", "statut", "statut_libelle", "rang_attente", "date_inscription", "present",
                  "abandon", "note_initiale", "note_finale", "progression", "reussite", "certifie", "observation", "assiduite", "note_session", "note_formateur",
                  "date_evaluation", "document", "eligibilite"]

    def get_entreprise_nom(self, o):
        return o.participant.entreprise.nom if o.participant.entreprise_id else None

    def get_assiduite(self, o):
        return services.assiduite(o, self.context.get("nb_seances"))

    def get_progression(self, o):
        return float(o.note_finale - o.note_initiale) if o.note_finale is not None and o.note_initiale is not None else None

    def get_document(self, o):
        c = CertificatFormation.objects.filter(inscription=o).first()
        return {"id": c.pk, "numero": c.numero, "type": c.type_document, "annule": c.annule} if c else None

    def get_eligibilite(self, o):
        t, raison = services.eligibilite(o, self.context.get("nb_seances"))
        return {"type": t, "raison": raison}


class SessionGestionSerializer(serializers.ModelSerializer):
    formation_titre = serializers.CharField(source="formation.titre", read_only=True)
    formation_certifiante = serializers.BooleanField(source="formation.certifiante", read_only=True)
    formation_note_reussite = serializers.DecimalField(source="formation.note_reussite", max_digits=4, decimal_places=2, read_only=True)
    formation_assiduite_min = serializers.IntegerField(source="formation.assiduite_min", read_only=True)
    formateur_nom = serializers.SerializerMethodField()
    formateurs_associes_noms = serializers.SerializerMethodField()
    entreprise_nom = serializers.CharField(source="entreprise.nom", read_only=True, default=None)
    salle_nom = serializers.CharField(source="salle.nom", read_only=True, default=None)
    salle_capacite = serializers.IntegerField(source="salle.capacite", read_only=True, default=None)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    demande_numero = serializers.CharField(source="demande.numero", read_only=True, default=None)
    ligne_plan_intitule = serializers.CharField(source="ligne_plan.intitule", read_only=True, default=None)
    nb_inscrits = serializers.IntegerField(read_only=True, default=0)
    nb_attente = serializers.IntegerField(read_only=True, default=0)
    nb_seances = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = SessionFormation
        fields = ["id", "code", "formation", "formation_titre", "formation_certifiante", "formation_note_reussite", "formation_assiduite_min", "formateur", "formateur_nom", "formateurs_associes", "formateurs_associes_noms",
                  "entreprise", "entreprise_nom", "salle", "salle_nom", "salle_capacite", "lieu", "date_debut", "date_fin_prevue", "date_fin_reelle", "statut", "statut_libelle",
                  "capacite_max", "cout_revient", "evaluation_session", "evaluation_formateur", "demande", "demande_numero", "ligne_plan", "ligne_plan_intitule",
                  "convocations_le", "nb_inscrits", "nb_attente", "nb_seances"]
        read_only_fields = ["code", "statut", "date_fin_reelle", "evaluation_session", "evaluation_formateur", "demande", "convocations_le"]

    def get_formateur_nom(self, o):
        return o.formateur.nom_complet if o.formateur else None

    def get_formateurs_associes_noms(self, o):
        return [f.nom_complet for f in o.formateurs_associes.all()]

    def validate(self, attrs):
        salle = attrs.get("salle", getattr(self.instance, "salle", None))
        cap = attrs.get("capacite_max", getattr(self.instance, "capacite_max", 0))
        if salle and salle.capacite and cap and cap > salle.capacite:
            raise serializers.ValidationError({"capacite_max": f"La salle {salle.nom} accueille {salle.capacite} personnes au plus."})
        return attrs


class SessionGestionViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = SessionGestionSerializer
    permission_classes = [LectureOuFormateur]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = (SessionFormation.objects.select_related("formation", "formateur__user", "entreprise", "salle", "demande", "ligne_plan")
              .prefetch_related("formateurs_associes__user")
              .annotate(nb_inscrits=Count("inscriptions", filter=Q(inscriptions__statut="INSCRIT"), distinct=True),
                        nb_attente=Count("inscriptions", filter=Q(inscriptions__statut="LISTE_ATTENTE"), distinct=True),
                        nb_seances=Count("seances", distinct=True)))
        p = self.request.query_params
        if intervenant_seul(self.request.user):
            qs = _mes_sessions(qs, self.request.user)
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("formation"):
            qs = qs.filter(formation_id=p["formation"])
        if p.get("annee"):
            qs = qs.filter(date_debut__year=p["annee"])
        if p.get("mes_sessions") == "1":
            qs = _mes_sessions(qs, self.request.user)
        if p.get("search"):
            qs = qs.filter(Q(formation__titre__icontains=p["search"]) | Q(code__icontains=p["search"]) | Q(entreprise__nom__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        _exiger(self.request, 2)
        serializer.save(code=services._numero("SES", SessionFormation, "code"))

    def perform_update(self, serializer):
        _exiger(self.request, 2)
        if serializer.instance.statut in ("TERMINEE", "ANNULEE"):
            raise ValidationError({"detail": "Session close : non modifiable."})
        serializer.save()

    def retrieve(self, request, *args, **kwargs):
        s = self.get_object()
        nb = s.seances.filter(emargements__isnull=False).distinct().count()
        data = self.get_serializer(s).data
        data["seances"] = SeanceSerializer(s.seances.select_related("salle", "formateur__user"), many=True).data
        data["inscriptions"] = InscriptionGestionSerializer(
            s.inscriptions.select_related("participant__entreprise").order_by("statut", "rang_attente", "participant__nom"), many=True, context={"nb_seances": nb}).data
        data["seances_emargees"] = nb
        data["droits"] = {"gerer": socle.peut(request.user, MODULE, 2), "animer": socle.peut(request.user, MODULE, 2) or services.est_formateur_de(request.user, s)}
        return Response(data)

    @action(detail=True, methods=["post"])
    def seances(self, request, pk=None):
        s = self.get_object()
        _exiger(request, 2)
        ser = SeanceSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        seance = services.enregistrer_seance(s, ser.validated_data)
        journaliser(request, "CREATE", seance, changements={"session": s.code})
        return Response(SeanceSerializer(seance).data, status=201)

    @action(detail=True, methods=["post"])
    def inscrire(self, request, pk=None):
        """{participant} ou {nom, prenom, email, entreprise} pour un nouveau participant."""
        s = self.get_object()
        _exiger(request, 2)
        d = request.data
        if d.get("participant"):
            p = ParticipantDFIR.objects.filter(pk=d["participant"]).first()
            if p is None:
                raise ValidationError({"participant": "Participant introuvable."})
        else:
            if not (d.get("nom") or "").strip():
                raise ValidationError({"nom": "Nom obligatoire."})
            email = (d.get("email") or "").strip()
            p = ParticipantDFIR.objects.filter(email__iexact=email).first() if email else None
            if p is None:
                p = ParticipantDFIR.objects.create(nom=d["nom"].strip(), prenom=(d.get("prenom") or "").strip(), email=email,
                                                   entreprise=EntrepriseDFIR.objects.filter(pk=d.get("entreprise")).first() if d.get("entreprise") else s.entreprise)
        ins = services.inscrire(s, p)
        journaliser(request, "CREATE", ins, changements={"session": s.code, "statut": ins.statut})
        return Response(InscriptionGestionSerializer(ins).data, status=201)

    @action(detail=True, methods=["post"])
    def resultats(self, request, pk=None):
        s = self.get_object()
        _peut_animer(request, s)
        lignes = request.data if isinstance(request.data, list) else request.data.get("lignes", [])
        services.saisir_resultats(s, lignes)
        journaliser(request, "UPDATE", s, changements={"resultats": len(lignes)})
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        s = self.get_object()
        _exiger(request, 2)
        services.cloturer_session(s)
        journaliser(request, "UPDATE", s, changements={"statut": "TERMINEE"})
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        s = self.get_object()
        _exiger(request, 2)
        services.annuler_session(s, request.data.get("motif", ""))
        journaliser(request, "UPDATE", s, changements={"statut": "ANNULEE", "motif": request.data.get("motif", "")})
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def delivrer(self, request, pk=None):
        s = self.get_object()
        _exiger(request, 2)
        crees = services.delivrer_documents(s)
        journaliser(request, "CREATE", s, changements={"documents": [c.numero for c in crees]})
        return Response({"crees": len(crees), "numeros": [c.numero for c in crees]})

    @action(detail=True, methods=["get"])
    def convocations(self, request, pk=None):
        s = self.get_object()
        ins = s.inscriptions.filter(statut="INSCRIT").select_related("participant__entreprise")
        if request.query_params.get("inscription"):
            ins = ins.filter(pk=request.query_params["inscription"])
        if not ins.exists():
            raise ValidationError({"detail": "Aucun participant inscrit."})
        return _pdf(documents.convocations_pdf(s, ins), f"convocations-{s.code or s.pk}.pdf")

    @action(detail=True, methods=["post"], url_path="envoyer-convocations")
    def envoyer_convocations(self, request, pk=None):
        s = self.get_object()
        _exiger(request, 2)
        envoyes, sans_email = [], []
        for ins in s.inscriptions.filter(statut="INSCRIT").select_related("participant__entreprise"):
            email = (ins.participant.email or "").strip()
            if not email:
                sans_email.append(str(ins.participant))
                continue
            m = EmailMessage(subject=f"Convocation - {s.formation.titre}",
                             body=f"Bonjour,\n\nVeuillez trouver ci-joint votre convocation à la formation « {s.formation.titre} ».\n\nLa DFIR - LANEMA",
                             to=[email])
            m.attach(f"convocation-{s.code or s.pk}.pdf", documents.convocations_pdf(s, [ins]), "application/pdf")
            m.send(fail_silently=True)
            envoyes.append(email)
        s.convocations_le = timezone.now()
        s.save(update_fields=["convocations_le"])
        journaliser(request, "UPDATE", s, changements={"convocations": len(envoyes)})
        return Response({"envoyes": len(envoyes), "sans_email": sans_email})


class SeanceViewSet(AuditMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    serializer_class = SeanceSerializer
    permission_classes = [LectureOuFormateur]
    queryset = SeanceSession.objects.select_related("session__formation", "salle", "formateur__user")

    def get_queryset(self):
        qs = super().get_queryset()
        if intervenant_seul(self.request.user):
            ids = _mes_sessions(SessionFormation.objects.all(), self.request.user).values_list("pk", flat=True)
            qs = qs.filter(session_id__in=list(ids))
        return qs

    http_method_names = ["get", "patch", "post", "delete", "head", "options"]

    def update(self, request, *args, **kwargs):
        _exiger(request, 2)
        seance = self.get_object()
        ser = self.get_serializer(seance, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        seance = services.enregistrer_seance(seance.session, ser.validated_data, seance)
        journaliser(request, "UPDATE", seance, changements={k: str(v) for k, v in ser.validated_data.items()})
        return Response(self.get_serializer(seance).data)

    def destroy(self, request, *args, **kwargs):
        _exiger(request, 2)
        seance = self.get_object()
        journaliser(request, "DELETE", seance)
        services.supprimer_seance(seance)
        return Response(status=204)

    @action(detail=True, methods=["get", "post"])
    def emargement(self, request, pk=None):
        seance = self.get_object()
        if request.method == "POST":
            _peut_animer(request, seance.session)
            lignes = request.data if isinstance(request.data, list) else request.data.get("lignes", [])
            services.emarger(seance, lignes, request.user)
            journaliser(request, "UPDATE", seance, changements={"emargement": len(lignes)})
        em = {e.inscription_id: e for e in seance.emargements.all()}
        return Response({"seance": self.get_serializer(seance).data, "lignes": [
            {"inscription": i.pk, "participant": str(i.participant), "entreprise": i.participant.entreprise.nom if i.participant.entreprise_id else None,
             "present": em[i.pk].present if i.pk in em else None, "retard": em[i.pk].retard if i.pk in em else False,
             "motif_absence": em[i.pk].motif_absence if i.pk in em else ""}
            for i in seance.session.inscriptions.filter(statut="INSCRIT").select_related("participant__entreprise").order_by("participant__nom")]})

    @action(detail=True, methods=["get"])
    def feuille(self, request, pk=None):
        seance = self.get_object()
        return _pdf(documents.feuille_emargement_pdf(seance), f"emargement-{seance.session.code or seance.session_id}-{seance.date}.pdf")


class InscriptionGestionViewSet(mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = InscriptionGestionSerializer
    permission_classes = [LectureOuFormateur]
    queryset = InscriptionParticipant.objects.select_related("participant__entreprise", "session__formation")

    def get_queryset(self):
        qs = super().get_queryset()
        if intervenant_seul(self.request.user):
            ids = _mes_sessions(SessionFormation.objects.all(), self.request.user).values_list("pk", flat=True)
            qs = qs.filter(session_id__in=list(ids))
        return qs

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        _exiger(request, 2)
        ins = self.get_object()
        promu = services.annuler_inscription(ins, request.data.get("motif", ""))
        journaliser(request, "UPDATE", ins, changements={"statut": "ANNULE", "promu": str(promu.participant) if promu else None})
        return Response({"annulee": ins.pk, "promu": str(promu.participant) if promu else None})


# ====================================================================== Attestations et certificats
class DocumentSerializer(serializers.ModelSerializer):
    participant_nom = serializers.CharField(source="inscription.participant.__str__", read_only=True)
    entreprise_nom = serializers.SerializerMethodField()
    formation_titre = serializers.CharField(source="inscription.session.formation.titre", read_only=True)
    session_code = serializers.CharField(source="inscription.session.code", read_only=True)
    session = serializers.IntegerField(source="inscription.session_id", read_only=True)
    type_libelle = serializers.CharField(source="get_type_document_display", read_only=True)
    lien_verification = serializers.SerializerMethodField()

    class Meta:
        model = CertificatFormation
        fields = ["id", "numero", "type_document", "type_libelle", "participant_nom", "entreprise_nom", "formation_titre", "session", "session_code", "date_delivrance",
                  "code_verification", "lien_verification", "annule", "motif_annulation"]

    def get_entreprise_nom(self, o):
        p = o.inscription.participant
        return p.entreprise.nom if p.entreprise_id else None

    def get_lien_verification(self, o):
        return documents.lien_verification(o)


class DocumentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = DocumentSerializer
    permission_classes = [droit(MODULE, 1, 2)]

    def get_queryset(self):
        qs = CertificatFormation.objects.select_related("inscription__participant__entreprise", "inscription__session__formation")
        p = self.request.query_params
        if p.get("session"):
            qs = qs.filter(inscription__session_id=p["session"])
        if p.get("type"):
            qs = qs.filter(type_document=p["type"])
        if p.get("search"):
            qs = qs.filter(Q(numero__icontains=p["search"]) | Q(inscription__participant__nom__icontains=p["search"]) | Q(inscription__session__formation__titre__icontains=p["search"]))
        return qs

    @action(detail=True, methods=["get"])
    def pdf(self, request, pk=None):
        c = self.get_object()
        return _pdf(documents.attestation_pdf(c), f"{c.numero}.pdf")

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        _exiger(request, 3)
        c = services.annuler_document(self.get_object(), request.data.get("motif", ""))
        journaliser(request, "UPDATE", c, changements={"annule": True, "motif": c.motif_annulation})
        return Response(self.get_serializer(c).data)


# ====================================================================== Plan annuel
class LignePlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = LignePlanFormation
        fields = ["id", "plan", "formation", "intitule", "public_cible", "trimestre", "sessions_prevues", "participants_prevus", "budget_prevu", "recettes_prevues", "responsable"]

    def validate(self, attrs):
        plan = attrs.get("plan", getattr(self.instance, "plan", None))
        if plan and plan.statut == "CLOTURE":
            raise serializers.ValidationError("Plan clôturé : non modifiable.")
        return attrs


class PlanSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    valide_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = PlanFormation
        fields = ["id", "annee", "titre", "objectifs", "statut", "statut_libelle", "valide_par_nom", "valide_le", "created_at"]
        read_only_fields = ["statut", "valide_le"]

    def get_valide_par_nom(self, o):
        return _nom(o.valide_par)


class PlanViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = PlanSerializer
    permission_classes = [droit(MODULE, 1, 2)]
    queryset = PlanFormation.objects.select_related("valide_par")
    http_method_names = ["get", "post", "patch", "head", "options"]

    def retrieve(self, request, *args, **kwargs):
        p = self.get_object()
        return Response({**self.get_serializer(p).data, **services.suivi_plan(p)})

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        _exiger_directeur(request)
        p = services.valider_plan(self.get_object(), request.user)
        journaliser(request, "VALIDATE", p)
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        _exiger_directeur(request)
        p = self.get_object()
        if p.statut != "VALIDE":
            raise ValidationError({"detail": "Seul un plan validé peut être clôturé."})
        p.statut = "CLOTURE"
        p.save(update_fields=["statut"])
        journaliser(request, "UPDATE", p, changements={"statut": "CLOTURE"})
        return self.retrieve(request, pk=pk)


class LignePlanViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = LignePlanSerializer
    permission_classes = [droit(MODULE, 1, 2)]
    queryset = LignePlanFormation.objects.all()

    def perform_destroy(self, instance):
        if instance.sessions.exists():
            raise ValidationError({"detail": "Des sessions sont rattachées à cette action : la conserver."})
        if instance.plan.statut != "BROUILLON":
            raise ValidationError({"detail": "Plan validé : une action ne peut plus être retirée."})
        instance.delete()


# ====================================================================== Tableau de bord et listes
class TableauView(APIView):
    permission_classes = [droit(MODULE, 1)]

    def get(self, request):
        a = request.query_params.get("annee")
        return Response(services.tableau_de_bord(int(a) if a else None))


class ReferencesView(APIView):
    """Listes pour les formulaires : formations, formateurs, salles, entreprises, participants, domaines, prestations DFIR, agents DFIR."""

    permission_classes = [LectureOuFormateur]

    def get(self, request):
        from daaf_moyens_generaux.models import Salle
        from dfir_formateurs.models import FormateurDFIR
        from dfir_socle.models import Referentiel
        from revenue.models import Prestation

        niveau = socle.niveau(request.user, MODULE)
        base = {"niveau": niveau, "directeur": bool(socle.fonctions_de(request.user) & {"DFIR_DIRECTEUR", "DFIR_ADMIN"}),
                "formateur_id": getattr(getattr(request.user, "formateur_dfir", None), "pk", None)}
        if niveau < 1:  # intervenant seul : pas d'accès au fichier des participants ni aux listes de gestion
            return Response({**base, **{k: [] for k in ("formations", "formateurs", "salles", "entreprises", "participants", "domaines", "prestations", "agents", "plans")}})
        q = (request.query_params.get("participant") or "").strip()
        participants = ParticipantDFIR.objects.select_related("entreprise")
        participants = participants.filter(Q(nom__icontains=q) | Q(prenom__icontains=q) | Q(email__icontains=q)) if q else participants.order_by("-created_at")
        return Response({
            **base,
            "formations": [{"id": f.pk, "titre": f.titre, "reference": f.reference, "certifiante": f.certifiante} for f in Formation.objects.filter(actif=True)],
            "formateurs": [{"id": f.pk, "nom": f.nom_complet, "specialite": f.specialite, "type": f.type_intervenant}
                           for f in FormateurDFIR.objects.select_related("user").filter(disponible=True, actif=True)],
            "salles": [{"id": s.pk, "nom": s.nom, "capacite": s.capacite} for s in Salle.objects.all()],
            "entreprises": [{"id": e.pk, "nom": e.nom} for e in EntrepriseDFIR.objects.filter(actif=True)],
            "participants": [{"id": p.pk, "nom": str(p), "email": p.email, "entreprise": p.entreprise.nom if p.entreprise_id else None} for p in participants[:50]],
            "domaines": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel="DOMAINE_FORMATION", actif=True)],
            "prestations": [{"id": p.pk, "libelle": p.libelle, "code": p.code, "tarif_ht": p.tarif_a()}
                            for p in Prestation.objects.filter(actif=True, direction__nom=socle.NOM_DFIR)],
            "agents": [{"id": u["id"], "nom": u["nom"]} for u in _agents_dfir()],
            "plans": [{"id": p.pk, "annee": p.annee, "lignes": [{"id": l.pk, "intitule": l.intitule} for l in p.lignes.all()]}
                      for p in PlanFormation.objects.exclude(statut="CLOTURE").prefetch_related("lignes")],
        })


def _agents_dfir():
    from django.contrib.auth.models import User

    qs = User.objects.filter(is_active=True).filter(Q(profile__direction__nom=socle.NOM_DFIR) | Q(fonctions_dfir__isnull=False)).distinct().order_by("last_name")
    return [{"id": u.pk, "nom": _nom(u)} for u in qs]
