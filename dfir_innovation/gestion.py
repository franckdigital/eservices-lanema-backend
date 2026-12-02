"""API du Lot 5 DFIR (/api/dfir/innovation/gestion/). Boîte à idées ouverte à tout agent du LANEMA (chacun voit ses idées).
Le reste suit la matrice DFIR, module INNOVATION (1 consultation, 2 saisie, 3 validation) ; l'équipe d'un projet y contribue."""
from django.db.models import Q
from rest_framework import mixins, permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_socle import services as socle
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import (ActionTransfert, BeneficiaireTransfert, EtapeInnovation, EvaluationIdee, IdeeInnovation, MethodeProcede, ProjetInnovation, Prototype,
                     TestPrototype)

MODULE = "INNOVATION"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _niv(request):
    return socle.niveau(request.user, MODULE)


def _exiger(request, n):
    if _niv(request) < n:
        raise PermissionDenied("Droits insuffisants sur le module Innovation et transfert.")


def _mes_projets(qs, user, prefixe=""):
    f = getattr(user, "formateur_dfir", None)
    if f is None:
        return qs.none()
    return qs.filter(Q(**{f"{prefixe}responsable": f}) | Q(**{f"{prefixe}equipe__intervenant": f})).distinct()


def _contribuer(request, p):
    if p is None:
        _exiger(request, 2)
    elif not (_niv(request) >= 2 or services.membre_de(request.user, p)):
        raise PermissionDenied("Réservé au service Innovation et à l'équipe du projet.")


class Connecte(permissions.IsAuthenticated):
    pass


# ====================================================================== Boîte à idées
class EvaluationSerializer(serializers.ModelSerializer):
    evaluateur_nom = serializers.SerializerMethodField()
    score = serializers.FloatField(read_only=True)

    class Meta:
        model = EvaluationIdee
        fields = ["id", "pertinence", "faisabilite", "impact", "cout", "originalite", "avis", "commentaire", "score", "evaluateur_nom", "created_at"]

    def get_evaluateur_nom(self, o):
        return _nom(o.evaluateur)


class IdeeSerializer(serializers.ModelSerializer):
    auteur_nom = serializers.SerializerMethodField()
    auteur_direction = serializers.SerializerMethodField()
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    domaine_libelle = serializers.CharField(source="domaine.libelle", read_only=True, default=None)
    score = serializers.SerializerMethodField()
    nb_evaluations = serializers.SerializerMethodField()
    projet = serializers.SerializerMethodField()

    class Meta:
        model = IdeeInnovation
        fields = ["id", "numero", "titre", "probleme", "description", "benefices", "domaine", "domaine_libelle", "auteur_nom", "auteur_direction", "co_auteurs", "statut",
                  "statut_libelle", "motif", "score", "nb_evaluations", "projet", "created_at"]
        read_only_fields = ["numero", "statut", "motif", "created_at"]

    def get_auteur_nom(self, o):
        return _nom(o.auteur)

    def get_auteur_direction(self, o):
        p = getattr(o.auteur, "profile", None)
        return p.direction.nom if p and p.direction_id else None

    def get_score(self, o):
        return services.score(o)

    def get_nb_evaluations(self, o):
        return o.evaluations.count()

    def get_projet(self, o):
        p = o.projets.first()
        return {"id": p.pk, "reference": p.reference} if p else None


class IdeeViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = IdeeSerializer
    permission_classes = [Connecte]

    def get_queryset(self):
        qs = IdeeInnovation.objects.select_related("auteur__profile__direction", "domaine").prefetch_related("evaluations", "projets")
        p = self.request.query_params
        if _niv(self.request) < 1 or p.get("miennes") == "1":
            qs = qs.filter(auteur=self.request.user)
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("search"):
            qs = qs.filter(Q(titre__icontains=p["search"]) | Q(numero__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        serializer.instance = services.deposer_idee(serializer.validated_data, self.request.user, self.request)
        journaliser(self.request, "CREATE", serializer.instance)

    def retrieve(self, request, *args, **kwargs):
        i = self.get_object()
        data = self.get_serializer(i).data
        if _niv(request) >= 1:
            data["evaluations"] = EvaluationSerializer(i.evaluations.select_related("evaluateur"), many=True).data
            from workflow import engine

            v = i.instance_validation
            data["validation"] = {"statut": v.statut, "etape": (engine.etape_courante(v).libelle if v.statut == "EN_COURS" and engine.etape_courante(v) else None)} if v else None
        data["droits"] = {"evaluer": _niv(request) >= 2 and i.auteur_id != request.user.pk and i.statut == "EN_EVALUATION",
                          "lancer": _niv(request) >= 2 and i.statut == "RETENUE"}
        return Response(data)

    @action(detail=True, methods=["post"])
    def evaluer(self, request, pk=None):
        _exiger(request, 2)
        i = self.get_object()
        services.evaluer_idee(i, request.user, request.data)
        journaliser(request, "UPDATE", i, changements={"evaluation": _nom(request.user)})
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"], url_path="lancer-projet")
    def lancer_projet(self, request, pk=None):
        from dfir_formateurs.models import FormateurDFIR

        _exiger(request, 2)
        d = request.data
        resp = FormateurDFIR.objects.filter(pk=d.get("responsable")).first() if d.get("responsable") else None
        p = services.lancer_projet(self.get_object(), {"titre": d.get("titre"), "objectifs": d.get("objectifs"), "responsable": resp,
                                                       "date_fin_prevue": d.get("date_fin_prevue") or None, "budget_previsionnel": d.get("budget_previsionnel") or 0}, request.user)
        journaliser(request, "CREATE", p, changements={"idee": p.idee.numero})
        return Response({"projet": p.pk, "reference": p.reference})


# ====================================================================== Projets d'innovation
class ProjetSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    responsable_nom = serializers.CharField(source="responsable.nom_complet", read_only=True, default=None)
    idee_numero = serializers.CharField(source="idee.numero", read_only=True, default=None)
    avancement = serializers.SerializerMethodField()

    class Meta:
        model = ProjetInnovation
        fields = ["id", "reference", "titre", "description", "objectifs", "statut", "statut_libelle", "responsable", "responsable_nom", "idee", "idee_numero", "partenaires",
                  "partenariat", "date_lancement", "date_fin_prevue", "date_fin_reelle", "budget_previsionnel", "projet_finance", "prototype_realise", "methode_developpee",
                  "mis_en_oeuvre", "mise_en_oeuvre", "date_mise_en_oeuvre", "motif", "avancement"]
        read_only_fields = ["reference", "statut", "idee", "date_lancement", "date_fin_reelle", "prototype_realise", "methode_developpee", "mis_en_oeuvre", "mise_en_oeuvre",
                            "date_mise_en_oeuvre", "motif"]

    def get_avancement(self, o):
        e = list(o.etapes.all())
        return round(sum(100 if x.statut == "TERMINEE" else x.avancement for x in e) / len(e), 1) if e else None


class ProjetViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ProjetSerializer
    permission_classes = [Connecte]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = ProjetInnovation.objects.select_related("responsable__user", "idee").prefetch_related("etapes")
        if _niv(self.request) < 1:
            qs = _mes_projets(qs, self.request.user)
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("search"):
            qs = qs.filter(Q(titre__icontains=p["search"]) | Q(reference__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        _exiger(self.request, 2)
        serializer.save(reference=services._numero("PI", ProjetInnovation, "reference"), cree_par=self.request.user)

    def perform_update(self, serializer):
        _contribuer(self.request, serializer.instance)
        if serializer.instance.statut != "EN_COURS":
            raise ValidationError({"detail": "Projet clos."})
        serializer.save()

    def retrieve(self, request, *args, **kwargs):
        p = self.get_object()
        data = self.get_serializer(p).data
        fin = {"budget_previsionnel": p.budget_previsionnel, "projet_finance": None}
        if p.projet_finance_id:
            from analytique.services import rapport_projet

            r = rapport_projet(p.projet_finance)
            fin = {**fin, "projet_finance": {"code": p.projet_finance.code, "intitule": p.projet_finance.intitule}, **{k: r[k] for k in ("financement", "engage", "paye", "taux_execution")}}
        data.update({
            "equipe": [{"id": a.pk, "nom": a.intervenant.nom_complet, "type": a.intervenant.type_intervenant, "role": a.get_role_display(), "heures_prevues": a.heures_prevues,
                        "statut": a.statut} for a in p.equipe.select_related("intervenant__user")],
            "etapes": EtapeSerializer(p.etapes.all(), many=True).data,
            "prototypes": PrototypeSerializer(p.prototypes.prefetch_related("tests__realise_par").select_related("valide_par"), many=True, context={"request": request}).data,
            "methodes": MethodeSerializer(p.methodes.select_related("redige_par", "valide_par"), many=True, context={"request": request}).data,
            "transferts": [{"id": t.pk, "numero": t.numero, "intitule": t.intitule, "statut": t.get_statut_display(), **services.bilan_action(t)} for t in p.transferts.prefetch_related("beneficiaires")],
            "finances": fin,
            "droits": {"gerer": _niv(request) >= 2, "valider": _niv(request) >= 3, "contribuer": _niv(request) >= 2 or services.membre_de(request.user, p)},
        })
        return Response(data)

    @action(detail=True, methods=["post"])
    def equipe(self, request, pk=None):
        from dfir_formateurs.models import FormateurDFIR

        _exiger(request, 2)
        p = self.get_object()
        f = FormateurDFIR.objects.filter(pk=request.data.get("intervenant"), actif=True).first()
        if f is None:
            raise ValidationError({"intervenant": "Intervenant introuvable."})
        services.ajouter_membre(p, f, request.data.get("role"), request.data.get("heures_prevues"), request.user)
        journaliser(request, "UPDATE", p, changements={"membre": f.nom_complet})
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"], url_path="mettre-en-oeuvre")
    def mettre_en_oeuvre(self, request, pk=None):
        _exiger(request, 3)
        p = services.mettre_en_oeuvre(self.get_object(), request.data.get("mise_en_oeuvre", ""))
        journaliser(request, "UPDATE", p, changements={"mis_en_oeuvre": True})
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def cloturer(self, request, pk=None):
        _exiger(request, 3)
        statut = "ABANDONNE" if request.data.get("abandon") else "ACHEVE"
        p = services.cloturer(self.get_object(), statut, request.data.get("motif", ""))
        journaliser(request, "UPDATE", p, changements={"statut": statut})
        return self.retrieve(request, pk=pk)


class EtapeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)

    class Meta:
        model = EtapeInnovation
        fields = ["id", "projet", "ordre", "intitule", "date_fin_prevue", "avancement", "statut", "statut_libelle"]

    def validate(self, attrs):
        if attrs.get("avancement") is not None and attrs["avancement"] > 100:
            raise serializers.ValidationError({"avancement": "Entre 0 et 100."})
        if attrs.get("statut") == "TERMINEE":
            attrs["avancement"] = 100
        return attrs


class _ParProjet(AuditMixin, viewsets.ModelViewSet):
    permission_classes = [Connecte]

    def projet_de(self, obj):
        return obj.projet

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("projet"):
            qs = qs.filter(projet_id=self.request.query_params["projet"])
        if _niv(self.request) < 1:
            qs = qs.filter(projet__in=_mes_projets(ProjetInnovation.objects.all(), self.request.user))
        return qs

    def perform_create(self, serializer):
        _contribuer(self.request, serializer.validated_data.get("projet"))
        self.enregistrer(serializer)

    def enregistrer(self, serializer):
        serializer.save()

    def perform_update(self, serializer):
        _contribuer(self.request, self.projet_de(serializer.instance))
        serializer.save()

    def perform_destroy(self, instance):
        _contribuer(self.request, self.projet_de(instance))
        instance.delete()


class EtapeViewSet(_ParProjet):
    queryset = EtapeInnovation.objects.all()
    serializer_class = EtapeSerializer


# ====================================================================== Prototypes
class TestSerializer(serializers.ModelSerializer):
    realise_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = TestPrototype
        fields = ["id", "date_test", "protocole", "resultats", "conforme", "realise_par_nom"]

    def get_realise_par_nom(self, o):
        return _nom(o.realise_par)


class PrototypeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    tests = TestSerializer(many=True, read_only=True)
    valide_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = Prototype
        fields = ["id", "projet", "nom", "version", "description", "modifications", "document", "statut", "statut_libelle", "tests", "valide_par_nom", "valide_le", "created_at"]
        read_only_fields = ["version", "statut", "valide_le"]
        validators = []  # le numéro de version est attribué par le service (nouvelle_version_prototype)

    def get_valide_par_nom(self, o):
        return _nom(o.valide_par)


class PrototypeViewSet(_ParProjet):
    queryset = Prototype.objects.prefetch_related("tests__realise_par").select_related("valide_par", "projet")
    serializer_class = PrototypeSerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def enregistrer(self, serializer):
        d = serializer.validated_data
        serializer.instance = services.nouvelle_version_prototype(d["projet"], d["nom"], {k: v for k, v in d.items() if k not in ("projet", "nom")})

    def perform_update(self, serializer):
        if serializer.instance.statut in ("VALIDE", "ABANDONNE"):
            raise ValidationError({"detail": "Prototype validé ou abandonné : créer une nouvelle version."})
        super().perform_update(serializer)

    @action(detail=True, methods=["post"])
    def tests(self, request, pk=None):
        proto = self.get_object()
        _contribuer(request, proto.projet)
        if proto.statut in ("VALIDE", "ABANDONNE"):
            raise ValidationError({"detail": "Prototype clos : tester une nouvelle version."})
        ser = TestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ser.save(prototype=proto, realise_par=request.user)
        if proto.statut == "EN_CONCEPTION":
            proto.statut = "EN_TEST"
            proto.save(update_fields=["statut"])
        journaliser(request, "CREATE", proto, changements={"test": "conforme" if ser.validated_data["conforme"] else "non conforme"})
        return Response(PrototypeSerializer(Prototype.objects.get(pk=proto.pk), context={"request": request}).data, status=201)

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        _exiger(request, 3)
        proto = services.valider_prototype(self.get_object(), request.user)
        journaliser(request, "VALIDATE", proto)
        return Response(PrototypeSerializer(proto, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def abandonner(self, request, pk=None):
        proto = self.get_object()
        _contribuer(request, proto.projet)
        if proto.statut == "VALIDE":
            raise ValidationError({"detail": "Prototype validé."})
        proto.statut = "ABANDONNE"
        proto.save(update_fields=["statut"])
        return Response(PrototypeSerializer(proto, context={"request": request}).data)


# ====================================================================== Méthodes et procédés
class MethodeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    type_libelle = serializers.CharField(source="get_type_methode_display", read_only=True)
    redige_par_nom = serializers.SerializerMethodField()
    valide_par_nom = serializers.SerializerMethodField()
    projet_reference = serializers.CharField(source="projet.reference", read_only=True, default=None)

    class Meta:
        model = MethodeProcede
        fields = ["id", "projet", "projet_reference", "type_methode", "type_libelle", "code", "titre", "version", "domaine_application", "contenu", "document", "statut",
                  "statut_libelle", "redige_par_nom", "valide_par_nom", "valide_le", "motif", "created_at"]
        read_only_fields = ["version", "statut", "valide_le", "motif"]

    def get_redige_par_nom(self, o):
        return _nom(o.redige_par)

    def get_valide_par_nom(self, o):
        return _nom(o.valide_par)

    def validate_code(self, v):
        v = v.strip().upper()
        if not self.instance and MethodeProcede.objects.filter(code=v).exists():
            raise serializers.ValidationError("Code déjà utilisé : réviser la méthode existante (nouvelle version).")
        return v


class MethodeViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = MethodeSerializer
    permission_classes = [Connecte]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = MethodeProcede.objects.select_related("projet", "redige_par", "valide_par")
        if _niv(self.request) < 1:
            qs = qs.filter(Q(projet__in=_mes_projets(ProjetInnovation.objects.all(), self.request.user)) | Q(statut="VALIDEE"))
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("en_vigueur") == "1":
            qs = qs.filter(statut="VALIDEE")
        if p.get("search"):
            qs = qs.filter(Q(titre__icontains=p["search"]) | Q(code__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        _contribuer(self.request, serializer.validated_data.get("projet"))
        serializer.save(redige_par=self.request.user)

    def perform_update(self, serializer):
        _contribuer(self.request, serializer.instance.projet)
        if serializer.instance.statut not in ("BROUILLON", "REJETEE"):
            raise ValidationError({"detail": "Méthode soumise ou validée : réviser par une nouvelle version."})
        serializer.save()

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        m = self.get_object()
        _contribuer(request, m.projet)
        return Response(self.get_serializer(services.soumettre_methode(m)).data)

    @action(detail=True, methods=["post"])
    def decider(self, request, pk=None):
        _exiger(request, 3)
        m = services.decider_methode(self.get_object(), request.user, bool(request.data.get("valider")), request.data.get("motif", ""))
        journaliser(request, "VALIDATE" if m.statut == "VALIDEE" else "REJECT", m, changements={"version": m.version})
        return Response(self.get_serializer(m).data)

    @action(detail=True, methods=["post"])
    def reviser(self, request, pk=None):
        m = self.get_object()
        _contribuer(request, m.projet)
        n = services.nouvelle_version_methode(m, request.user)
        return Response(self.get_serializer(n).data, status=201)


# ====================================================================== Transfert de compétences
class BeneficiaireSerializer(serializers.ModelSerializer):
    application_libelle = serializers.CharField(source="get_application_display", read_only=True)

    class Meta:
        model = BeneficiaireTransfert
        fields = ["id", "action", "nom", "fonction", "structure", "user", "niveau_avant", "niveau_apres", "application", "application_libelle", "commentaire_application",
                  "date_evaluation_application"]


class ActionSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    public_libelle = serializers.CharField(source="get_public_display", read_only=True)
    entreprise_nom = serializers.CharField(source="entreprise.nom", read_only=True, default=None)
    projet_reference = serializers.CharField(source="projet.reference", read_only=True, default=None)
    methode_libelle = serializers.SerializerMethodField()
    competences_libelles = serializers.SerializerMethodField()
    experts_noms = serializers.SerializerMethodField()
    bilan_chiffre = serializers.SerializerMethodField()

    class Meta:
        model = ActionTransfert
        fields = ["id", "numero", "intitule", "objectifs", "public", "public_libelle", "entreprise", "entreprise_nom", "competences", "competences_libelles", "experts",
                  "experts_noms", "projet", "projet_reference", "methode", "methode_libelle", "sessions", "date_debut", "date_fin", "nombre_heures", "statut", "statut_libelle",
                  "bilan", "bilan_chiffre"]
        read_only_fields = ["numero", "statut"]

    def get_methode_libelle(self, o):
        return f"{o.methode.code} v{o.methode.version} · {o.methode.titre}" if o.methode_id else None

    def get_competences_libelles(self, o):
        return [c.libelle for c in o.competences.all()]

    def get_experts_noms(self, o):
        return [f.nom_complet for f in o.experts.all()]

    def get_bilan_chiffre(self, o):
        return services.bilan_action(o)

    def validate(self, attrs):
        g = lambda k: attrs.get(k, getattr(self.instance, k, None))  # noqa: E731
        if g("date_fin") and g("date_debut") and g("date_fin") < g("date_debut"):
            raise serializers.ValidationError("La date de fin précède la date de début.")
        if g("public") == "ENTREPRISE" and not g("entreprise"):
            raise serializers.ValidationError({"entreprise": "Entreprise bénéficiaire obligatoire."})
        return attrs


class Gestion(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and socle.peut(u, MODULE, 1 if request.method in permissions.SAFE_METHODS else 2))


class ActionViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ActionSerializer
    permission_classes = [Gestion]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = ActionTransfert.objects.select_related("entreprise", "projet", "methode").prefetch_related("competences", "experts__user", "beneficiaires")
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("search"):
            qs = qs.filter(Q(intitule__icontains=p["search"]) | Q(numero__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        d = dict(serializer.validated_data)
        m2m = {k: d.pop(k, []) for k in ("competences", "experts", "sessions")}
        a = services.creer_action(d, self.request.user)
        for k, v in m2m.items():
            getattr(a, k).set(v)
        serializer.instance = a

    def perform_update(self, serializer):
        if serializer.instance.statut in ("TERMINEE", "ANNULEE"):
            raise ValidationError({"detail": "Action close."})
        serializer.save()

    def retrieve(self, request, *args, **kwargs):
        a = self.get_object()
        data = self.get_serializer(a).data
        data["beneficiaires"] = BeneficiaireSerializer(a.beneficiaires.all(), many=True).data
        data["sessions_detail"] = [{"id": s.pk, "code": s.code, "formation": s.formation.titre, "statut": s.get_statut_display()} for s in a.sessions.select_related("formation")]
        return Response(data)

    @action(detail=True, methods=["post"])
    def demarrer(self, request, pk=None):
        a = self.get_object()
        if a.statut != "PLANIFIEE":
            raise ValidationError({"detail": "Action déjà démarrée ou close."})
        a.statut = "EN_COURS"
        a.save(update_fields=["statut"])
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def terminer(self, request, pk=None):
        a = services.terminer_action(self.get_object(), request.data.get("bilan", ""))
        journaliser(request, "UPDATE", a, changements={"statut": "TERMINEE"})
        return self.retrieve(request, pk=pk)


class BeneficiaireViewSet(AuditMixin, viewsets.ModelViewSet):
    """Bénéficiaires : niveau avant/après (acquis), puis évaluation de l'application, y compris après la fin de l'action."""

    serializer_class = BeneficiaireSerializer
    permission_classes = [Gestion]

    def get_queryset(self):
        qs = BeneficiaireTransfert.objects.all()
        a = self.request.query_params.get("action")
        return qs.filter(action_id=a) if a else qs

    def perform_create(self, serializer):
        if serializer.validated_data["action"].statut in ("TERMINEE", "ANNULEE"):
            raise ValidationError({"detail": "Action close."})
        serializer.save()


# ====================================================================== Impact et références
class ImpactView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        _exiger(request, 1)
        a = request.query_params.get("annee")
        return Response(services.impact(int(a) if a else None))


class ReferencesView(APIView):
    permission_classes = [Connecte]

    def get(self, request):
        from analytique.models import ProjetFinance
        from dfir_formateurs.models import FormateurDFIR
        from dfir_formations.models import SessionFormation
        from dfir_participants.models import EntrepriseDFIR
        from dfir_socle.models import Referentiel

        niv = _niv(request)
        base = {"niveau": niv, "intervenant_id": getattr(getattr(request.user, "formateur_dfir", None), "pk", None),
                "domaines": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel__in=["DOMAINE_RECHERCHE", "DOMAINE_FORMATION"], actif=True)]}
        if niv < 1:
            return Response({**base, "intervenants": [], "competences": [], "entreprises": [], "projets": [], "methodes": [], "sessions": [], "projets_finances": []})
        return Response({
            **base,
            "intervenants": [{"id": f.pk, "nom": f.nom_complet, "type": f.type_intervenant} for f in FormateurDFIR.objects.filter(actif=True).select_related("user")],
            "competences": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel="COMPETENCE", actif=True)],
            "entreprises": [{"id": e.pk, "nom": e.nom} for e in EntrepriseDFIR.objects.filter(actif=True)],
            "projets": [{"id": p.pk, "reference": p.reference, "titre": p.titre} for p in ProjetInnovation.objects.filter(statut="EN_COURS")],
            "methodes": [{"id": m.pk, "libelle": f"{m.code} v{m.version} · {m.titre}"} for m in MethodeProcede.objects.filter(statut="VALIDEE")],
            "sessions": [{"id": s.pk, "libelle": f"{s.code} · {s.formation.titre}"} for s in SessionFormation.objects.exclude(statut="ANNULEE").select_related("formation")[:200]],
            "projets_finances": [{"id": p.pk, "code": p.code, "intitule": p.intitule} for p in ProjetFinance.objects.exclude(statut="CLOTURE")],
        })
