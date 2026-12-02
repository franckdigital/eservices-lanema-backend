"""API du Lot 3 DFIR (/api/dfir/formateurs/gestion/). Droits : matrice DFIR, module FORMATEURS (1 consultation, 2 saisie,
3 validation). Le tarif des externes n'est visible qu'en saisie (ou par le suivi financier). Un intervenant consulte sa
fiche et déclare ses indisponibilités."""
from django.contrib.auth.models import User
from django.db.models import Count, Q
from rest_framework import mixins, permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_socle import services as socle
from dfir_socle.views import droit
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import (AffectationIntervenant, CompetenceIntervenant, EvaluationIntervenant, ExperienceIntervenant, FormateurDFIR, Indisponibilite,
                     LigneVacation, QualificationIntervenant, Vacation)

MODULE = "FORMATEURS"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _niv(request):
    return socle.niveau(request.user, MODULE)


def _voit_tarifs(request):
    return _niv(request) >= 2 or socle.peut(request.user, "FINANCES", 2)


def _exiger(request, n):
    if _niv(request) < n:
        raise PermissionDenied("Droits insuffisants sur le module Formateurs et experts.")


def _moi(request):
    return getattr(request.user, "formateur_dfir", None)


# ====================================================================== Intervenants
class IntervenantSerializer(serializers.ModelSerializer):
    nom_complet = serializers.CharField(read_only=True)
    type_libelle = serializers.CharField(source="get_type_intervenant_display", read_only=True)
    categorie_libelle = serializers.CharField(source="get_categorie_display", read_only=True)
    domaines_libelles = serializers.SerializerMethodField()
    tiers_nom = serializers.CharField(source="tiers.raison_sociale", read_only=True, default=None)
    competences_resume = serializers.SerializerMethodField()
    email_contact = serializers.CharField(read_only=True)
    direction = serializers.SerializerMethodField()

    class Meta:
        model = FormateurDFIR
        fields = ["id", "user", "nom_complet", "type_intervenant", "type_libelle", "categorie", "categorie_libelle", "nom", "prenom", "email", "email_contact", "telephone",
                  "organisme", "titre", "specialite", "biographie", "domaines", "domaines_libelles", "date_qualification", "disponible", "actif", "tarif_horaire", "tiers",
                  "tiers_nom", "competences_resume", "direction", "created_at"]
        read_only_fields = ["created_at"]

    def get_domaines_libelles(self, o):
        return [d.libelle for d in o.domaines.all()]

    def get_competences_resume(self, o):
        return [{"libelle": c.competence.libelle, "niveau": c.niveau} for c in o.competences.all()][:6]

    def get_direction(self, o):
        p = getattr(o.user, "profile", None) if o.user_id else None
        return p.direction.nom if p and p.direction_id else None

    def to_representation(self, o):
        d = super().to_representation(o)
        req = self.context.get("request")
        if req and not _voit_tarifs(req):
            d["tarif_horaire"] = None
        return d

    def validate(self, attrs):
        typ = attrs.get("type_intervenant", getattr(self.instance, "type_intervenant", "INTERNE"))
        user = attrs.get("user", getattr(self.instance, "user", None))
        if typ == "INTERNE" and not user:
            raise serializers.ValidationError({"user": "Un intervenant interne est un agent : choisir son compte."})
        if typ == "EXTERNE":
            if not (attrs.get("nom") or getattr(self.instance, "nom", "")):
                raise serializers.ValidationError({"nom": "Nom obligatoire pour un intervenant externe."})
        if typ == "INTERNE" and attrs.get("tarif_horaire"):
            raise serializers.ValidationError({"tarif_horaire": "Pas de vacation pour les agents du LANEMA (règles de rémunération à cadrer)."})
        return attrs


class QualificationSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_qualification_display", read_only=True)

    class Meta:
        model = QualificationIntervenant
        fields = ["id", "intervenant", "type_qualification", "type_libelle", "intitule", "organisme", "date_obtention", "date_expiration", "piece", "created_at"]


class ExperienceSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExperienceIntervenant
        fields = ["id", "intervenant", "poste", "organisme", "date_debut", "date_fin", "description"]


class CompetenceSerializer(serializers.ModelSerializer):
    libelle = serializers.CharField(source="competence.libelle", read_only=True)
    niveau_libelle = serializers.CharField(source="get_niveau_display", read_only=True)

    class Meta:
        model = CompetenceIntervenant
        fields = ["id", "intervenant", "competence", "libelle", "niveau", "niveau_libelle", "commentaire"]

    def validate_competence(self, v):
        if v.type_referentiel != "COMPETENCE":
            raise serializers.ValidationError("Choisir une valeur du référentiel des compétences.")
        return v


class IndisponibiliteSerializer(serializers.ModelSerializer):
    motif_libelle = serializers.CharField(source="get_motif_display", read_only=True)
    saisi_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = Indisponibilite
        fields = ["id", "intervenant", "date_debut", "date_fin", "motif", "motif_libelle", "commentaire", "saisi_par_nom", "created_at"]

    def get_saisi_par_nom(self, o):
        return _nom(o.saisi_par)

    def validate(self, attrs):
        d, f = attrs.get("date_debut", getattr(self.instance, "date_debut", None)), attrs.get("date_fin", getattr(self.instance, "date_fin", None))
        if d and f and f < d:
            raise serializers.ValidationError("La date de fin précède la date de début.")
        return attrs


class AffectationSerializer(serializers.ModelSerializer):
    intervenant_nom = serializers.CharField(source="intervenant.nom_complet", read_only=True)
    type_libelle = serializers.CharField(source="get_type_activite_display", read_only=True)
    role_libelle = serializers.CharField(source="get_role_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)

    class Meta:
        model = AffectationIntervenant
        fields = ["id", "intervenant", "intervenant_nom", "type_activite", "type_libelle", "libelle", "reference", "role", "role_libelle", "date_debut", "date_fin",
                  "bloquant", "heures_prevues", "heures_realisees", "statut", "statut_libelle", "created_at"]

    def validate(self, attrs):
        g = lambda k: attrs.get(k, getattr(self.instance, k, None))  # noqa: E731
        if g("date_fin") < g("date_debut"):
            raise serializers.ValidationError("La date de fin précède la date de début.")
        if g("statut") == "REALISEE" and not g("heures_realisees"):
            raise serializers.ValidationError({"heures_realisees": "Indiquer les heures réalisées."})
        if g("bloquant") and g("statut") != "ANNULEE":
            conf = services.conflits_periode(g("intervenant"), g("date_debut"), g("date_fin"), exclure_affectation=self.instance.pk if self.instance else None)
            if conf:
                raise serializers.ValidationError({"detail": " ".join(conf[:4])})
        return attrs


class EvaluationSerializer(serializers.ModelSerializer):
    evaluateur_nom = serializers.SerializerMethodField()
    moyenne = serializers.FloatField(read_only=True)
    session_code = serializers.CharField(source="session.code", read_only=True, default=None)
    affectation_libelle = serializers.CharField(source="affectation.libelle", read_only=True, default=None)

    class Meta:
        model = EvaluationIntervenant
        fields = ["id", "intervenant", "session", "session_code", "affectation", "affectation_libelle", "maitrise", "pedagogie", "fiabilite", "moyenne", "commentaire",
                  "evaluateur_nom", "created_at"]

    def get_evaluateur_nom(self, o):
        return _nom(o.evaluateur)

    def validate(self, attrs):
        services.valider_notes({**{k: getattr(self.instance, k, None) for k in ("maitrise", "pedagogie", "fiabilite")}, **attrs})
        return attrs


class VacationLigneSerializer(serializers.ModelSerializer):
    montant = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)

    class Meta:
        model = LigneVacation
        fields = ["id", "libelle", "session", "affectation", "heures", "tarif_horaire", "montant"]


class VacationSerializer(serializers.ModelSerializer):
    intervenant_nom = serializers.CharField(source="intervenant.nom_complet", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    lignes = VacationLigneSerializer(many=True, read_only=True)
    montant = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    heures = serializers.DecimalField(max_digits=9, decimal_places=1, read_only=True)
    dossier = serializers.SerializerMethodField()
    cree_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = Vacation
        fields = ["id", "numero", "intervenant", "intervenant_nom", "periode_debut", "periode_fin", "objet", "statut", "statut_libelle", "lignes", "heures", "montant",
                  "dossier", "observation", "cree_par_nom", "transmise_le", "created_at"]

    def get_dossier(self, o):
        d = o.dossier_depense
        return {"id": d.pk, "numero": d.numero, "statut": d.statut, "statut_libelle": d.get_statut_display()} if d else None

    def get_cree_par_nom(self, o):
        return _nom(o.cree_par)


class IntervenantViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = IntervenantSerializer
    permission_classes = [droit(MODULE, 1, 2)]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = FormateurDFIR.objects.select_related("user__profile__direction", "tiers").prefetch_related("domaines", "competences__competence")
        p = self.request.query_params
        for champ, cle in (("type_intervenant", "type"), ("categorie", "categorie")):
            if p.get(cle):
                qs = qs.filter(**{champ: p[cle]})
        if p.get("actif") == "1":
            qs = qs.filter(actif=True)
        if p.get("competence"):
            qs = qs.filter(competences__competence_id=p["competence"], competences__niveau__gte=int(p.get("niveau") or 1))
        if p.get("domaine"):
            qs = qs.filter(domaines=p["domaine"])
        if p.get("search"):
            s = p["search"]
            qs = qs.filter(Q(nom__icontains=s) | Q(prenom__icontains=s) | Q(user__first_name__icontains=s) | Q(user__last_name__icontains=s) | Q(specialite__icontains=s)
                           | Q(organisme__icontains=s))
        return qs.distinct()

    def retrieve(self, request, *args, **kwargs):
        return Response(fiche(self.get_object(), request))


def fiche(f, request):
    annee = request.query_params.get("annee")
    data = IntervenantSerializer(f, context={"request": request}).data
    data.update({
        "qualifications": QualificationSerializer(f.qualifications.all(), many=True, context={"request": request}).data,
        "experiences": ExperienceSerializer(f.experiences.all(), many=True).data,
        "competences": CompetenceSerializer(f.competences.select_related("competence"), many=True).data,
        "indisponibilites": IndisponibiliteSerializer(f.indisponibilites.select_related("saisi_par"), many=True).data,
        "interventions": services.interventions(f, int(annee) if annee else None),
        "evaluations": EvaluationSerializer(f.evaluations.select_related("evaluateur", "session", "affectation"), many=True).data,
        "statistiques": services.statistiques(f, int(annee) if annee else None),
        "vacations": VacationSerializer(f.vacations.prefetch_related("lignes").select_related("dossier_depense"), many=True).data if _voit_tarifs(request) else [],
        "droits": {"gerer": _niv(request) >= 2, "evaluer": _niv(request) >= 3, "indisponibilites": _niv(request) >= 2 or _moi(request) == f},
    })
    return data


class _SousRessource(AuditMixin, viewsets.ModelViewSet):
    """Éléments rattachés à un intervenant (filtre ?intervenant=). Écriture : niveau `ecriture`."""

    ecriture = 2
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("intervenant"):
            qs = qs.filter(intervenant_id=self.request.query_params["intervenant"])
        if _niv(self.request) < 1:
            moi = _moi(self.request)
            qs = qs.filter(intervenant=moi) if moi else qs.none()
        return qs

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method in permissions.SAFE_METHODS:
            if _niv(request) < 1 and _moi(request) is None:
                raise PermissionDenied("Accès réservé.")
        elif not self.ecriture_autorisee(request):
            raise PermissionDenied("Droits insuffisants sur le module Formateurs et experts.")

    def ecriture_autorisee(self, request):
        return _niv(request) >= self.ecriture


class QualificationViewSet(_SousRessource):
    queryset = QualificationIntervenant.objects.all()
    serializer_class = QualificationSerializer


class ExperienceViewSet(_SousRessource):
    queryset = ExperienceIntervenant.objects.all()
    serializer_class = ExperienceSerializer


class CompetenceViewSet(_SousRessource):
    queryset = CompetenceIntervenant.objects.select_related("competence")
    serializer_class = CompetenceSerializer


class IndisponibiliteViewSet(_SousRessource):
    """Saisie par le service, ou par l'intervenant lui-même pour sa propre fiche. Les séances programmées sur la période sont signalées (à réaffecter)."""

    queryset = Indisponibilite.objects.select_related("saisi_par", "intervenant__user")
    serializer_class = IndisponibiliteSerializer

    def ecriture_autorisee(self, request):
        return _niv(request) >= 2 or _moi(request) is not None

    def _controle_proprietaire(self, intervenant):
        if _niv(self.request) < 2 and intervenant != _moi(self.request):
            raise PermissionDenied("Vous ne pouvez déclarer que vos propres indisponibilités.")

    def perform_create(self, serializer):
        self._controle_proprietaire(serializer.validated_data["intervenant"])
        serializer.save(saisi_par=self.request.user)

    def perform_update(self, serializer):
        self._controle_proprietaire(serializer.instance.intervenant)
        serializer.save()

    def perform_destroy(self, instance):
        self._controle_proprietaire(instance.intervenant)
        instance.delete()

    def create(self, request, *args, **kwargs):
        r = super().create(request, *args, **kwargs)
        i = Indisponibilite.objects.get(pk=r.data["id"])
        r.data["seances_a_reaffecter"] = [{"id": s.pk, "session": s.session_id, "date": s.date, "formation": s.session.formation.titre}
                                          for s in services.seances_de(i.intervenant).filter(date__gte=i.date_debut, date__lte=i.date_fin)]
        return r


class AffectationViewSet(_SousRessource):
    queryset = AffectationIntervenant.objects.select_related("intervenant__user")
    serializer_class = AffectationSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        p = self.request.query_params
        if p.get("type"):
            qs = qs.filter(type_activite=p["type"])
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        return qs

    def perform_create(self, serializer):
        serializer.save(cree_par=self.request.user)

    def perform_destroy(self, instance):
        if LigneVacation.objects.filter(affectation=instance).exists():
            raise ValidationError({"detail": "Affectation reprise sur une vacation : l'annuler plutôt que la supprimer."})
        instance.delete()


class EvaluationViewSet(_SousRessource):
    queryset = EvaluationIntervenant.objects.select_related("evaluateur", "session", "affectation")
    serializer_class = EvaluationSerializer
    ecriture = 3
    http_method_names = ["get", "post", "head", "options"]

    def perform_create(self, serializer):
        if serializer.validated_data["intervenant"] == _moi(self.request):
            raise PermissionDenied("On ne s'évalue pas soi-même.")
        serializer.save(evaluateur=self.request.user)


# ====================================================================== Vacations
class VacationLecture(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (socle.peut(u, MODULE, 1) or socle.peut(u, "FINANCES", 1)))


class VacationViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = VacationSerializer
    permission_classes = [VacationLecture]

    def get_queryset(self):
        qs = Vacation.objects.select_related("intervenant__user", "dossier_depense", "cree_par").prefetch_related("lignes")
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("intervenant"):
            qs = qs.filter(intervenant_id=p["intervenant"])
        return qs

    def create(self, request):
        _exiger(request, 2)
        f = FormateurDFIR.objects.filter(pk=request.data.get("intervenant")).first()
        if f is None:
            raise ValidationError({"intervenant": "Intervenant introuvable."})
        d = serializers.DateField()
        try:
            debut, fin = d.to_internal_value(request.data.get("periode_debut")), d.to_internal_value(request.data.get("periode_fin"))
        except serializers.ValidationError:
            raise ValidationError({"detail": "Période obligatoire (dates de début et de fin)."})
        v = services.preparer_vacation(f, debut, fin, request.user, request.data.get("objet", ""))
        journaliser(request, "CREATE", v, changements={"montant": str(v.montant)})
        return Response(self.get_serializer(v).data, status=201)

    @action(detail=True, methods=["patch"], url_path=r"lignes/(?P<ligne>\d+)")
    def ligne(self, request, pk=None, ligne=None):
        _exiger(request, 2)
        v = self.get_object()
        if v.statut != "BROUILLON":
            raise ValidationError({"detail": "Vacation transmise : non modifiable."})
        l = v.lignes.filter(pk=ligne).first()
        if l is None:
            raise ValidationError({"detail": "Ligne introuvable."})
        ser = VacationLigneSerializer(l, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        journaliser(request, "UPDATE", v, changements={"ligne": l.libelle, **{k: str(x) for k, x in ser.validated_data.items()}})
        return Response(self.get_serializer(Vacation.objects.get(pk=v.pk)).data)

    @action(detail=True, methods=["post"])
    def transmettre(self, request, pk=None):
        if not (_niv(request) >= 3 or socle.peut(request.user, "FINANCES", 2)):
            raise PermissionDenied("Transmission : chef de service, directeur ou gestionnaire financier de la DFIR.")
        v, message = services.transmettre_vacation(self.get_object(), request.user, request)
        journaliser(request, "VALIDATE", v, changements={"dossier": v.dossier_depense.numero})
        return Response({**self.get_serializer(v).data, "message": message})

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        _exiger(request, 2)
        v = self.get_object()
        if v.statut != "BROUILLON":
            raise ValidationError({"detail": "Une vacation transmise s'annule côté Service financier (demande de dépense)."})
        v.statut, v.observation = "ANNULEE", (request.data.get("motif") or "")[:2000]
        v.save(update_fields=["statut", "observation"])
        journaliser(request, "UPDATE", v, changements={"statut": "ANNULEE"})
        return Response(self.get_serializer(v).data)


# ====================================================================== Disponibilités, tableau, références, moi
class DisponiblesView(APIView):
    """?date=AAAA-MM-JJ[&heure_debut=HH:MM&heure_fin=HH:MM][&competence=id&niveau=n][&categorie=FORMATEUR|EXPERT]"""

    permission_classes = [droit(MODULE, 1)]

    def get(self, request):
        p = request.query_params
        try:
            jour = serializers.DateField().to_internal_value(p.get("date"))
            hd = serializers.TimeField().to_internal_value(p["heure_debut"]) if p.get("heure_debut") else None
            hf = serializers.TimeField().to_internal_value(p["heure_fin"]) if p.get("heure_fin") else None
        except serializers.ValidationError:
            raise ValidationError({"detail": "Date (et heures) invalides."})
        return Response(services.disponibles(jour, hd, hf, p.get("competence") or None, int(p.get("niveau") or 1), p.get("categorie") or None))


class TableauView(APIView):
    permission_classes = [droit(MODULE, 1)]

    def get(self, request):
        a = request.query_params.get("annee")
        data = services.tableau_de_bord(int(a) if a else None)
        if not _voit_tarifs(request):
            data["vacations"]["montant_transmis"] = None
        return Response(data)


class ReferencesView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from dfir_socle.models import Referentiel
        from referentiels.models import Tiers

        niv = _niv(request)
        moi = _moi(request)
        base = {"niveau": niv, "voit_tarifs": _voit_tarifs(request), "finances": socle.niveau(request.user, "FINANCES"), "moi": moi.pk if moi else None}
        if niv < 1:
            if moi is None and base["finances"] < 1:
                raise PermissionDenied("Accès réservé.")
            return Response({**base, "competences": [], "domaines": [], "agents": [], "tiers": [], "intervenants": []})
        pris = set(FormateurDFIR.objects.exclude(user=None).values_list("user_id", flat=True))
        return Response({
            **base,
            "competences": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel="COMPETENCE", actif=True)],
            "domaines": [{"id": r.pk, "libelle": r.libelle, "type": r.type_referentiel} for r in Referentiel.objects.filter(type_referentiel__in=["DOMAINE_FORMATION", "DOMAINE_RECHERCHE"], actif=True)],
            "agents": [{"id": u.pk, "nom": _nom(u), "direction": u.profile.direction.nom if hasattr(u, "profile") and u.profile.direction_id else None, "deja": u.pk in pris}
                       for u in User.objects.filter(is_active=True).select_related("profile__direction").order_by("last_name", "first_name")[:500]],
            "tiers": [{"id": t.pk, "nom": t.raison_sociale, "code": t.code} for t in Tiers.objects.filter(type_tiers__in=["FOURNISSEUR", "FOURNISSEUR_CLIENT", "AUTRE"])[:500]]
            if _voit_tarifs(request) else [],
            "intervenants": [{"id": f.pk, "nom": f.nom_complet, "type": f.type_intervenant} for f in FormateurDFIR.objects.filter(actif=True).select_related("user")],
        })


class MoiView(APIView):
    """Fiche de l'intervenant connecté (consultation, déclaration de ses indisponibilités)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        f = _moi(request)
        if f is None:
            return Response({"detail": "Vous n'avez pas de fiche d'intervenant DFIR."}, status=404)
        return Response(fiche(f, request))
