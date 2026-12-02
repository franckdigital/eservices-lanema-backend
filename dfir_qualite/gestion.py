"""API du Lot 9 DFIR (/api/dfir/qualite/gestion/). Matrice DFIR, module QUALITE (1 consultation, 2 saisie, 3 validation).
Tout agent de la DFIR enregistre une réclamation ou propose une amélioration ; les responsables désignés traitent ce qui leur est affecté."""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import mixins, permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_socle import services as socle
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import (ActionCAPA, ControleExigence, CritereQuestionnaire, EnqueteQualite, ExigenceQualite, NonConformiteDFIR, PropositionAmelioration, Questionnaire,
                     ReclamationDFIR, ReferentielQualite, ReponseEnquete)

MODULE = "QUALITE"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _niv(request):
    return socle.niveau(request.user, MODULE)


def _exiger(request, n):
    if _niv(request) < n:
        raise PermissionDenied("Droits insuffisants sur le module Qualité.")


class Membre(permissions.BasePermission):
    """Agent de la DFIR (ou niveau consultation sur le module)."""

    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (socle.peut(u, MODULE, 1) or socle.membre_dfir(u)))


class Gestion(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and socle.peut(u, MODULE, 1 if request.method in permissions.SAFE_METHODS else 2))


def _user(v):
    from django.contrib.auth.models import User

    return User.objects.filter(pk=v).first() if v else None


# ====================================================================== Questionnaires et enquêtes
class CritereSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = CritereQuestionnaire
        fields = ["id", "libelle", "type_critere", "echelle_max", "obligatoire", "ordre"]


class QuestionnaireSerializer(serializers.ModelSerializer):
    criteres = CritereSerializer(many=True)
    cible_libelle = serializers.CharField(source="get_cible_display", read_only=True)
    nb_enquetes = serializers.SerializerMethodField()

    class Meta:
        model = Questionnaire
        fields = ["id", "code", "titre", "cible", "cible_libelle", "introduction", "actif", "criteres", "nb_enquetes"]

    def get_nb_enquetes(self, o):
        return o.enquetes.count()

    def validate_criteres(self, v):
        if not v:
            raise serializers.ValidationError("Au moins un critère.")
        for c in v:
            if c.get("type_critere", "ECHELLE") == "ECHELLE" and not 2 <= c.get("echelle_max", 5) <= 10:
                raise serializers.ValidationError("Échelle de 2 à 10.")
        return v

    @transaction.atomic
    def create(self, data):
        criteres = data.pop("criteres")
        q = Questionnaire.objects.create(**data)
        for i, c in enumerate(criteres, 1):
            c.pop("id", None)
            CritereQuestionnaire.objects.create(questionnaire=q, **{"ordre": i, **c})
        return q

    @transaction.atomic
    def update(self, q, data):
        criteres = data.pop("criteres", None)
        for k, v in data.items():
            setattr(q, k, v)
        q.save()
        if criteres is not None:
            if q.enquetes.exists():
                raise serializers.ValidationError({"criteres": "Questionnaire déjà utilisé : en créer un nouveau pour changer les critères."})
            q.criteres.all().delete()
            for i, c in enumerate(criteres, 1):
                c.pop("id", None)
                CritereQuestionnaire.objects.create(questionnaire=q, **{"ordre": i, **c})
        return q


class QuestionnaireViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = QuestionnaireSerializer
    permission_classes = [Gestion]
    queryset = Questionnaire.objects.prefetch_related("criteres")
    http_method_names = ["get", "post", "patch", "head", "options"]

    def perform_create(self, serializer):
        serializer.save(cree_par=self.request.user)


class EnqueteSerializer(serializers.ModelSerializer):
    questionnaire_titre = serializers.CharField(source="questionnaire.titre", read_only=True)
    objet = serializers.SerializerMethodField()
    taux_reponse = serializers.SerializerMethodField()

    class Meta:
        model = EnqueteQualite
        fields = ["id", "numero", "questionnaire", "questionnaire_titre", "titre", "session", "mission", "projet", "objet", "date_cloture", "statut", "taux_reponse", "created_at"]
        read_only_fields = ["numero", "statut", "created_at"]

    def get_objet(self, o):
        if o.session_id:
            return f"Session {o.session.code or o.session_id} · {o.session.formation.titre}"
        if o.mission_id:
            return f"Mission {o.mission.reference} · {o.mission.entreprise.nom}"
        if o.projet_id:
            return f"{o.projet.reference} · {o.projet.titre}"
        return None

    def get_taux_reponse(self, o):
        total = o.reponses.count()
        return {"repondants": o.reponses.filter(repondu_le__isnull=False).count(), "destinataires": total}


class EnqueteViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = EnqueteSerializer
    permission_classes = [Gestion]
    queryset = EnqueteQualite.objects.select_related("questionnaire", "session__formation", "mission__entreprise", "projet")
    http_method_names = ["get", "post", "head", "options"]

    def perform_create(self, serializer):
        dest = [(d.get("nom", ""), d.get("email", "")) for d in self.request.data.get("destinataires", []) if d.get("email")]
        serializer.instance = services.creer_enquete(serializer.validated_data, self.request.user, dest)

    def retrieve(self, request, *args, **kwargs):
        e = self.get_object()
        data = self.get_serializer(e).data
        data["resultats"] = services.resultats(e)
        data["destinataires"] = [{"id": r.pk, "nom": r.destinataire_nom, "email": r.destinataire_email, "envoyee_le": r.envoyee_le, "repondu_le": r.repondu_le}
                                 for r in e.reponses.all()]
        return Response(data)

    @action(detail=True, methods=["post"])
    def envoyer(self, request, pk=None):
        n = services.envoyer(self.get_object())
        return Response({"envoyes": n})

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        e = self.get_object()
        e.statut = "CLOTUREE"
        e.save(update_fields=["statut"])
        return self.retrieve(request, pk=pk)


class EnquetePubliqueView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def _get(self, token):
        r = ReponseEnquete.objects.select_related("enquete__questionnaire").filter(token=token).first()
        if r is None:
            raise ValidationError({"detail": "Lien invalide."})
        return r

    def get(self, request, token):
        r = self._get(token)
        e = r.enquete
        return Response({"titre": e.titre, "introduction": e.questionnaire.introduction, "deja_repondu": r.repondu_le is not None,
                         "close": e.statut != "OUVERTE" or bool(e.date_cloture and e.date_cloture < timezone.localdate()),
                         "criteres": CritereSerializer(e.questionnaire.criteres.all(), many=True).data})

    def post(self, request, token):
        services.repondre(self._get(token), request.data)
        return Response({"detail": "Merci pour votre réponse."})


# ====================================================================== Réclamations
class ReclamationSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    canal_libelle = serializers.CharField(source="get_canal_display", read_only=True)
    domaine_libelle = serializers.CharField(source="get_domaine_display", read_only=True)
    responsable_nom = serializers.SerializerMethodField()
    entreprise_nom = serializers.CharField(source="entreprise.nom", read_only=True, default=None)
    echeance = serializers.SerializerMethodField()
    non_conformites = serializers.SerializerMethodField()

    class Meta:
        model = ReclamationDFIR
        fields = ["id", "numero", "objet", "description", "canal", "canal_libelle", "domaine", "domaine_libelle", "entreprise", "entreprise_nom", "participant", "contact_nom",
                  "contact_email", "session", "mission", "date_reception", "gravite", "fondee", "responsable", "responsable_nom", "delai_jours", "echeance", "analyse", "reponse",
                  "date_reponse", "date_traitement", "statut", "statut_libelle", "non_conformites"]
        read_only_fields = ["numero", "date_reception", "gravite", "fondee", "responsable", "analyse", "reponse", "date_reponse", "date_traitement", "statut"]

    def get_responsable_nom(self, o):
        return _nom(o.responsable)

    def get_echeance(self, o):
        return services.echeance(o)

    def get_non_conformites(self, o):
        return [{"id": n.pk, "numero": n.numero, "statut": n.get_statut_display()} for n in o.non_conformites.all()]


class ReclamationViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ReclamationSerializer
    permission_classes = [Membre]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs = ReclamationDFIR.objects.select_related("entreprise", "responsable").prefetch_related("non_conformites")
        if _niv(self.request) < 1:
            qs = qs.filter(Q(enregistree_par=self.request.user) | Q(responsable=self.request.user))
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("search"):
            qs = qs.filter(Q(objet__icontains=p["search"]) | Q(numero__icontains=p["search"]) | Q(contact_nom__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        serializer.instance = services.enregistrer_reclamation(serializer.validated_data, self.request.user)

    def _traiteur(self, request, r):
        if not (_niv(request) >= 2 or r.responsable_id == request.user.pk):
            raise PermissionDenied("Réservé au responsable désigné et au service qualité.")

    @action(detail=True, methods=["post"])
    def qualifier(self, request, pk=None):
        _exiger(request, 2)
        d = request.data
        r = services.qualifier(self.get_object(), d.get("fondee"), d.get("gravite"), _user(d.get("responsable")), d.get("delai_jours"))
        journaliser(request, "UPDATE", r, changements={"fondee": r.fondee, "gravite": r.gravite})
        return Response(self.get_serializer(r).data)

    @action(detail=True, methods=["post"])
    def repondre(self, request, pk=None):
        r = self.get_object()
        self._traiteur(request, r)
        services.repondre_reclamation(r, request.data.get("analyse", ""), request.data.get("reponse", ""))
        journaliser(request, "UPDATE", r, changements={"statut": "REPONDUE"})
        return Response(self.get_serializer(r).data)

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        _exiger(request, 2)
        r = services.cloturer_reclamation(self.get_object())
        return Response(self.get_serializer(r).data)

    @action(detail=True, methods=["post"], url_path="ouvrir-nc")
    def ouvrir_nc(self, request, pk=None):
        _exiger(request, 2)
        r = self.get_object()
        if not r.fondee:
            raise ValidationError({"detail": "Seule une réclamation fondée donne lieu à une non-conformité."})
        nc = services.ouvrir_nc({"origine": "RECLAMATION", "reclamation": r, "domaine": r.domaine, "description": f"{r.objet} : {r.description}"[:3000],
                                 "gravite": {"ELEVEE": "MAJEURE"}.get(r.gravite, "MINEURE"), "date_detection": r.date_reception, "responsable": r.responsable}, request.user)
        journaliser(request, "CREATE", nc, changements={"reclamation": r.numero})
        return Response({"id": nc.pk, "numero": nc.numero})


# ====================================================================== Non-conformités
class ActionSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_action_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    responsable_nom = serializers.SerializerMethodField()
    nc_numero = serializers.CharField(source="non_conformite.numero", read_only=True)

    class Meta:
        model = ActionCAPA
        fields = ["id", "non_conformite", "nc_numero", "type_action", "type_libelle", "description", "responsable", "responsable_nom", "echeance", "statut", "statut_libelle",
                  "realisee_le", "commentaire"]
        read_only_fields = ["non_conformite", "statut", "realisee_le"]

    def get_responsable_nom(self, o):
        return _nom(o.responsable)


class NCSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    origine_libelle = serializers.CharField(source="get_origine_display", read_only=True)
    gravite_libelle = serializers.CharField(source="get_gravite_display", read_only=True)
    domaine_libelle = serializers.CharField(source="get_domaine_display", read_only=True)
    responsable_nom = serializers.SerializerMethodField()
    verifie_par_nom = serializers.SerializerMethodField()
    reclamation_numero = serializers.CharField(source="reclamation.numero", read_only=True, default=None)
    nc_dg_reference = serializers.CharField(source="nc_dg.reference", read_only=True, default=None)

    class Meta:
        model = NonConformiteDFIR
        fields = ["id", "numero", "origine", "origine_libelle", "reclamation", "reclamation_numero", "audit", "domaine", "domaine_libelle", "description", "gravite",
                  "gravite_libelle", "date_detection", "causes", "correction", "responsable", "responsable_nom", "statut", "statut_libelle", "efficace", "verification",
                  "verifie_par_nom", "verifie_le", "nc_dg_reference", "created_at"]
        read_only_fields = ["numero", "causes", "statut", "efficace", "verification", "verifie_le", "created_at"]

    def get_responsable_nom(self, o):
        return _nom(o.responsable)

    def get_verifie_par_nom(self, o):
        return _nom(o.verifie_par)


class NCViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = NCSerializer
    permission_classes = [Membre]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = NonConformiteDFIR.objects.select_related("responsable", "verifie_par", "reclamation", "nc_dg")
        if _niv(self.request) < 1:
            qs = services.nc_a_traiter_par(self.request.user)
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("ouvertes") == "1":
            qs = qs.exclude(statut="CLOTUREE")
        return qs

    def perform_create(self, serializer):
        _exiger(self.request, 2)
        serializer.instance = services.ouvrir_nc(serializer.validated_data, self.request.user)

    def perform_update(self, serializer):
        _exiger(self.request, 2)
        if serializer.instance.statut == "CLOTUREE":
            raise ValidationError({"detail": "Non-conformité close."})
        serializer.save()

    def retrieve(self, request, *args, **kwargs):
        nc = self.get_object()
        data = self.get_serializer(nc).data
        data["actions"] = ActionSerializer(nc.actions.select_related("responsable"), many=True).data
        data["droits"] = {"gerer": _niv(request) >= 2 or nc.responsable_id == request.user.pk, "verifier": _niv(request) >= 3 and nc.responsable_id != request.user.pk}
        return Response(data)

    def _responsable(self, request, nc):
        if not (_niv(request) >= 2 or nc.responsable_id == request.user.pk):
            raise PermissionDenied("Réservé au responsable de la non-conformité et au service qualité.")

    @action(detail=True, methods=["post"])
    def analyser(self, request, pk=None):
        nc = self.get_object()
        self._responsable(request, nc)
        services.analyser(nc, request.data.get("causes", ""), request.data.get("correction", ""))
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def actions(self, request, pk=None):
        nc = self.get_object()
        self._responsable(request, nc)
        ser = ActionSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        services.ajouter_action(nc, ser.validated_data)
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def verifier(self, request, pk=None):
        _exiger(request, 3)
        nc = services.verifier(self.get_object(), request.user, bool(request.data.get("efficace")), request.data.get("verification", ""))
        journaliser(request, "VALIDATE" if nc.efficace else "REJECT", nc, changements={"efficace": nc.efficace})
        return self.retrieve(request, pk=pk)


class ActionViewSet(AuditMixin, mixins.ListModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    serializer_class = ActionSerializer
    permission_classes = [Membre]
    http_method_names = ["get", "patch", "post", "head", "options"]

    def get_queryset(self):
        qs = ActionCAPA.objects.select_related("non_conformite", "responsable")
        if _niv(self.request) < 1 or self.request.query_params.get("miennes") == "1":
            qs = qs.filter(responsable=self.request.user)
        if self.request.query_params.get("ouvertes") == "1":
            qs = qs.exclude(statut="REALISEE")
        return qs

    def _controle(self, a):
        if not (_niv(self.request) >= 2 or a.responsable_id == self.request.user.pk):
            raise PermissionDenied("Réservé au responsable de l'action et au service qualité.")
        if a.statut == "REALISEE":
            raise ValidationError({"detail": "Action déjà réalisée."})

    def perform_update(self, serializer):
        self._controle(serializer.instance)
        serializer.save()
        if serializer.instance.statut == "A_FAIRE":
            ActionCAPA.objects.filter(pk=serializer.instance.pk).update(statut="EN_COURS")

    @action(detail=True, methods=["post"])
    def realiser(self, request, pk=None):
        a = self.get_object()
        self._controle(a)
        services.realiser_action(a, request.data.get("commentaire", ""))
        return Response(self.get_serializer(a).data)


# ====================================================================== Référentiels qualité
class ControleSerializer(serializers.ModelSerializer):
    resultat_libelle = serializers.CharField(source="get_resultat_display", read_only=True)
    controle_par_nom = serializers.SerializerMethodField()
    nc_numero = serializers.CharField(source="non_conformite.numero", read_only=True, default=None)

    class Meta:
        model = ControleExigence
        fields = ["id", "exigence", "date_controle", "resultat", "resultat_libelle", "constat", "justificatif", "non_conformite", "nc_numero", "controle_par_nom", "created_at"]
        read_only_fields = ["non_conformite"]

    def get_controle_par_nom(self, o):
        return _nom(o.controle_par)


class ExigenceSerializer(serializers.ModelSerializer):
    dernier_controle = serializers.SerializerMethodField()
    responsable_nom = serializers.SerializerMethodField()

    class Meta:
        model = ExigenceQualite
        fields = ["id", "referentiel", "reference", "libelle", "domaine", "responsable", "responsable_nom", "applicable", "dernier_controle"]

    def get_dernier_controle(self, o):
        c = o.controles.first()
        return ControleSerializer(c, context=self.context).data if c else None

    def get_responsable_nom(self, o):
        return _nom(o.responsable)


class ReferentielSerializer(serializers.ModelSerializer):
    conformite = serializers.SerializerMethodField()

    class Meta:
        model = ReferentielQualite
        fields = ["id", "code", "titre", "version", "description", "actif", "conformite"]

    def get_conformite(self, o):
        return services.conformite(o)


class ReferentielViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ReferentielSerializer
    permission_classes = [Gestion]
    queryset = ReferentielQualite.objects.all()
    http_method_names = ["get", "post", "patch", "head", "options"]

    def retrieve(self, request, *args, **kwargs):
        r = self.get_object()
        data = self.get_serializer(r).data
        data["exigences"] = ExigenceSerializer(r.exigences.select_related("responsable").prefetch_related("controles"), many=True, context={"request": request}).data
        return Response(data)


class ExigenceViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ExigenceSerializer
    permission_classes = [Gestion]
    queryset = ExigenceQualite.objects.all()

    @action(detail=True, methods=["post"])
    def controler(self, request, pk=None):
        x = self.get_object()
        champs = {k: request.data.get(k) for k in ("date_controle", "resultat", "constat") if request.data.get(k) is not None}
        if request.FILES.get("justificatif"):
            champs["justificatif"] = request.FILES["justificatif"]
        ser = ControleSerializer(data={**champs, "exigence": x.pk})
        ser.is_valid(raise_exception=True)
        donnees = {k: v for k, v in ser.validated_data.items() if k != "exigence"}
        ouvrir = str(request.data.get("ouvrir_nc", "true")).lower() in ("1", "true", "oui")
        c = services.enregistrer_controle(x, donnees, request.user, avec_nc=ouvrir)
        journaliser(request, "CREATE", c, changements={"resultat": c.resultat, "nc": c.non_conformite.numero if c.non_conformite_id else None})
        return Response(ControleSerializer(c, context={"request": request}).data, status=201)


# ====================================================================== Propositions d'amélioration
class PropositionSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    origine_libelle = serializers.CharField(source="get_origine_display", read_only=True)
    proposee_par_nom = serializers.SerializerMethodField()
    responsable_nom = serializers.SerializerMethodField()

    class Meta:
        model = PropositionAmelioration
        fields = ["id", "numero", "titre", "description", "origine", "origine_libelle", "domaine", "formation", "proposee_par_nom", "statut", "statut_libelle", "responsable",
                  "responsable_nom", "echeance", "motif", "resultat", "realisee_le", "created_at"]
        read_only_fields = ["numero", "statut", "responsable", "echeance", "motif", "resultat", "realisee_le", "created_at"]

    def get_proposee_par_nom(self, o):
        return _nom(o.proposee_par)

    def get_responsable_nom(self, o):
        return _nom(o.responsable)


class PropositionViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = PropositionSerializer
    permission_classes = [Membre]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        qs = PropositionAmelioration.objects.select_related("proposee_par", "responsable")
        if _niv(self.request) < 1:
            qs = qs.filter(Q(proposee_par=self.request.user) | Q(responsable=self.request.user))
        s = self.request.query_params.get("statut")
        return qs.filter(statut=s) if s else qs

    def perform_create(self, serializer):
        serializer.instance = services.creer_proposition(serializer.validated_data, self.request.user)

    @action(detail=True, methods=["post"])
    def decider(self, request, pk=None):
        p = self.get_object()
        statut = request.data.get("statut")
        if statut in ("RETENUE", "REJETEE"):
            _exiger(request, 3)
        elif not (_niv(request) >= 2 or p.responsable_id == request.user.pk):
            raise PermissionDenied("Réservé au responsable de la proposition et au service qualité.")
        d = serializers.DateField(allow_null=True)
        services.decider_proposition(p, statut, request.data.get("motif", ""), _user(request.data.get("responsable")),
                                     d.to_internal_value(request.data["echeance"]) if request.data.get("echeance") else None, request.data.get("resultat", ""))
        journaliser(request, "UPDATE", p, changements={"statut": p.statut})
        return Response(self.get_serializer(p).data)


# ====================================================================== Tableau et références
class TableauView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        a = request.query_params.get("annee")
        return Response(services.tableau_de_bord(int(a) if a else None))


class ReferencesView(APIView):
    permission_classes = [Membre]

    def get(self, request):
        from django.contrib.auth.models import User

        from dfir_assistance.models import MissionAssistance
        from dfir_formations.models import Formation, SessionFormation
        from dfir_participants.models import EntrepriseDFIR
        from dfir_recherche.models import ProjetRecherche

        return Response({
            "niveau": _niv(request), "moi": request.user.pk,
            "agents": [{"id": u.pk, "nom": _nom(u)} for u in User.objects.filter(is_active=True).filter(Q(profile__direction__nom=socle.NOM_DFIR) | Q(fonctions_dfir__isnull=False)).distinct()],
            "entreprises": [{"id": e.pk, "nom": e.nom} for e in EntrepriseDFIR.objects.filter(actif=True)],
            "sessions": [{"id": s.pk, "libelle": f"{s.code or s.pk} · {s.formation.titre}"} for s in SessionFormation.objects.select_related("formation").order_by("-date_debut")[:200]],
            "missions": [{"id": m.pk, "libelle": f"{m.reference} · {m.objet or m.entreprise.nom}"} for m in MissionAssistance.objects.select_related("entreprise")[:200]],
            "projets": [{"id": p.pk, "libelle": f"{p.reference} · {p.titre}"} for p in ProjetRecherche.objects.all()[:200]],
            "formations": [{"id": f.pk, "titre": f.titre} for f in Formation.objects.filter(actif=True)],
            "questionnaires": [{"id": q.pk, "titre": q.titre, "cible": q.cible} for q in Questionnaire.objects.filter(actif=True)],
        })
