"""API du Lot 6 DFIR (/api/dfir/assistance/gestion/). Droits : matrice DFIR, module ASSISTANCE (1 consultation, 2 saisie,
3 validation). Les experts d'une mission (chef de mission ou affectés) y saisissent diagnostic, compte rendu et rapport."""
from django.db.models import Count, Q
from django.http import HttpResponse
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_participants.models import ContactEntreprise, EntrepriseDFIR
from dfir_socle import services as socle
from workflow.audit import AuditMixin, journaliser

from . import documents, services
from .models import ActionAmelioration, DemandeAssistance, DiagnosticMission, EnqueteSatisfaction, MissionAssistance

MODULE = "ASSISTANCE"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _niv(request):
    return socle.niveau(request.user, MODULE)


def _exiger(request, n):
    if _niv(request) < n:
        raise PermissionDenied("Droits insuffisants sur le module Assistance technique.")


def intervenant_seul(user):
    return not socle.peut(user, MODULE, 1) and getattr(user, "formateur_dfir", None) is not None


def _mes_missions(qs, user, prefixe=""):
    f = getattr(user, "formateur_dfir", None)
    if f is None:
        return qs.none()
    return qs.filter(Q(**{f"{prefixe}chef_mission": f}) | Q(**{f"{prefixe}experts__intervenant": f})).distinct()


def _peut_animer(request, m):
    if _niv(request) >= 2 or services.est_expert_de(request.user, m):
        return
    raise PermissionDenied("Réservé au service Assistance technique et aux experts de la mission.")


class Acces(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and (socle.peut(u, MODULE, 1) or intervenant_seul(u)))


class Gestion(permissions.BasePermission):
    """Lecture niveau 1, écriture niveau 2."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        return socle.peut(u, MODULE, 1 if request.method in permissions.SAFE_METHODS else 2)


# ====================================================================== Entreprises et contacts
class ContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContactEntreprise
        fields = ["id", "entreprise", "nom", "fonction", "email", "telephone", "principal"]


class EntrepriseSerializer(serializers.ModelSerializer):
    tiers_nom = serializers.CharField(source="tiers.raison_sociale", read_only=True, default=None)
    nb_missions = serializers.IntegerField(read_only=True, default=0)
    nb_demandes = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = EntrepriseDFIR
        fields = ["id", "nom", "secteur_activite", "contact", "email", "telephone", "adresse", "ville", "tiers", "tiers_nom", "actif", "nb_missions", "nb_demandes", "created_at"]
        read_only_fields = ["created_at"]


class EntrepriseViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = EntrepriseSerializer
    permission_classes = [Gestion]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = EntrepriseDFIR.objects.select_related("tiers").annotate(nb_missions=Count("missions_assistance", distinct=True), nb_demandes=Count("demandes_assistance", distinct=True))
        s = self.request.query_params.get("search")
        return qs.filter(Q(nom__icontains=s) | Q(secteur_activite__icontains=s) | Q(ville__icontains=s)) if s else qs

    def retrieve(self, request, *args, **kwargs):
        from dfir_formations.models import DemandeFormation, SessionFormation

        e = self.get_object()
        data = self.get_serializer(e).data
        data["contacts"] = ContactSerializer(e.contacts.all(), many=True).data
        hist = [{"type": "Demande d'assistance", "reference": d.numero, "libelle": d.objet, "date": d.created_at, "statut": d.get_statut_display()} for d in e.demandes_assistance.all()]
        hist += [{"type": "Mission d'assistance", "reference": m.reference, "libelle": m.objet or m.reference, "date": m.date_demande, "statut": m.get_statut_display(), "mission": m.pk}
                 for m in e.missions_assistance.all()]
        hist += [{"type": "Demande de formation", "reference": d.numero, "libelle": d.intitule, "date": d.created_at, "statut": d.get_statut_display()}
                 for d in DemandeFormation.objects.filter(entreprise=e)]
        hist += [{"type": "Session de formation", "reference": s.code, "libelle": s.formation.titre, "date": s.date_debut, "statut": s.get_statut_display()}
                 for s in SessionFormation.objects.filter(Q(entreprise=e) | Q(inscriptions__participant__entreprise=e)).distinct().select_related("formation")]
        data["historique"] = sorted(hist, key=lambda h: h["date"], reverse=True)
        data["participants_formes"] = e.participants.count()
        return Response(data)


class ContactViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ContactSerializer
    permission_classes = [Gestion]

    def get_queryset(self):
        qs = ContactEntreprise.objects.all()
        e = self.request.query_params.get("entreprise")
        return qs.filter(entreprise_id=e) if e else qs

    def perform_save(self, serializer):
        c = serializer.save()
        if c.principal:
            ContactEntreprise.objects.filter(entreprise=c.entreprise).exclude(pk=c.pk).update(principal=False)

    perform_create = perform_update = perform_save


# ====================================================================== Demandes
class DemandeSerializer(serializers.ModelSerializer):
    entreprise_nom = serializers.CharField(source="entreprise.nom", read_only=True)
    contact_nom = serializers.CharField(source="contact.nom", read_only=True, default=None)
    type_libelle = serializers.CharField(source="type_prestation.libelle", read_only=True, default=None)
    domaine_libelle = serializers.CharField(source="domaine.libelle", read_only=True, default=None)
    expert_nom = serializers.CharField(source="expert_propose.nom_complet", read_only=True, default=None)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    validation = serializers.SerializerMethodField()
    missions = serializers.SerializerMethodField()

    class Meta:
        model = DemandeAssistance
        fields = ["id", "numero", "entreprise", "entreprise_nom", "contact", "contact_nom", "type_prestation", "type_libelle", "domaine", "domaine_libelle", "objet", "besoin",
                  "lieu", "delai_souhaite", "qualification", "expert_propose", "expert_nom", "faisable", "duree_estimee_jours", "statut", "statut_libelle", "motif",
                  "validation", "missions", "created_at"]
        read_only_fields = ["numero", "statut", "motif", "created_at"]

    def get_validation(self, o):
        return _validation(o.instance_validation)

    def get_missions(self, o):
        return [{"id": m.pk, "reference": m.reference, "statut": m.get_statut_display()} for m in o.missions.all()]


def _validation(i):
    if i is None:
        return None
    from workflow import engine

    e = engine.etape_courante(i) if i.statut == "EN_COURS" else None
    return {"id": i.pk, "statut": i.statut, "etape": e.libelle if e else None,
            "historique": [{"etape": a.etape.libelle if a.etape else "", "acteur": _nom(a.acteur), "decision": a.decision, "commentaire": a.commentaire, "date": a.created_at}
                           for a in i.actions.select_related("etape", "acteur").order_by("created_at")]}


CHAMPS_QUALIFICATION = {"qualification", "expert_propose", "faisable", "duree_estimee_jours"}


class DemandeViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = DemandeSerializer
    permission_classes = [Gestion]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = DemandeAssistance.objects.select_related("entreprise", "contact", "type_prestation", "domaine", "expert_propose__user", "instance_validation").prefetch_related("missions")
        p = self.request.query_params
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("search"):
            qs = qs.filter(Q(objet__icontains=p["search"]) | Q(numero__icontains=p["search"]) | Q(entreprise__nom__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        serializer.instance = services.creer_demande(serializer.validated_data, self.request.user)

    def perform_update(self, serializer):
        d = serializer.instance
        if d.statut == "EN_VALIDATION" and not set(serializer.validated_data) <= CHAMPS_QUALIFICATION:
            raise ValidationError({"detail": "Demande en validation : seule la qualification peut être complétée."})
        if d.statut not in ("BROUILLON", "EN_VALIDATION"):
            raise ValidationError({"detail": "Demande close : non modifiable."})
        serializer.save()

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        return Response(self.get_serializer(services.soumettre_demande(self.get_object(), request.user, request)).data)

    @action(detail=True, methods=["post"], url_path="ouvrir-mission")
    def ouvrir_mission(self, request, pk=None):
        d = self.get_object()
        ser = MissionSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        m = services.ouvrir_mission(d, request.user, ser.validated_data)
        journaliser(request, "CREATE", m, changements={"demande": d.numero})
        return Response({"mission": m.pk, "reference": m.reference})

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        d = self.get_object()
        if d.statut not in ("BROUILLON", "VALIDEE"):
            raise ValidationError({"detail": "Seule une demande en brouillon ou validée (sans mission) peut être annulée."})
        d.statut, d.motif = "ANNULEE", (request.data.get("motif") or "")[:2000]
        d.save(update_fields=["statut", "motif", "updated_at"])
        journaliser(request, "UPDATE", d, changements={"statut": "ANNULEE"})
        return Response(self.get_serializer(d).data)


# ====================================================================== Missions
class MissionSerializer(serializers.ModelSerializer):
    entreprise_nom = serializers.CharField(source="entreprise.nom", read_only=True)
    contact_nom = serializers.CharField(source="contact.nom", read_only=True, default=None)
    chef_mission_nom = serializers.CharField(source="chef_mission.nom_complet", read_only=True, default=None)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    demande_numero = serializers.CharField(source="demande.numero", read_only=True, default=None)
    nb_experts = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = MissionAssistance
        fields = ["id", "reference", "entreprise", "entreprise_nom", "contact", "contact_nom", "demande", "demande_numero", "objet", "objectifs", "lieu", "moyens",
                  "date_debut_prevue", "date_fin_prevue", "date_debut", "date_fin", "chef_mission", "chef_mission_nom", "statut", "statut_libelle", "numero_om",
                  "compte_rendu", "synthese_rapport", "rapport_final", "motif", "diagnostic_realise", "plan_amelioration_elabore", "satisfaction", "nb_experts", "date_demande"]
        read_only_fields = ["reference", "demande", "statut", "numero_om", "date_debut", "date_fin", "motif", "diagnostic_realise", "plan_amelioration_elabore", "satisfaction"]

    def validate(self, attrs):
        g = lambda k: attrs.get(k, getattr(self.instance, k, None))  # noqa: E731
        if g("date_debut_prevue") and g("date_fin_prevue") and g("date_fin_prevue") < g("date_debut_prevue"):
            raise serializers.ValidationError("La date de fin précède la date de début.")
        return attrs


class ExpertSerializer(serializers.Serializer):
    def to_representation(self, a):
        return {"id": a.pk, "intervenant": a.intervenant_id, "nom": a.intervenant.nom_complet, "type": a.intervenant.type_intervenant, "role": a.role,
                "role_libelle": a.get_role_display(), "heures_prevues": a.heures_prevues, "heures_realisees": a.heures_realisees, "statut": a.statut,
                "statut_libelle": a.get_statut_display()}


class DiagnosticSerializer(serializers.ModelSerializer):
    realise_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = DiagnosticMission
        fields = ["id", "mission", "date_diagnostic", "perimetre", "constats", "points_forts", "points_amelioration", "recommandations", "realise_par_nom", "created_at"]

    def get_realise_par_nom(self, o):
        return _nom(o.realise_par)


class ActionSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    priorite_libelle = serializers.CharField(source="get_priorite_display", read_only=True)

    class Meta:
        model = ActionAmelioration
        fields = ["id", "mission", "intitule", "description", "responsable", "echeance", "priorite", "priorite_libelle", "statut", "statut_libelle", "avancement",
                  "commentaire_suivi", "efficacite", "mis_a_jour_le"]

    def validate(self, attrs):
        if attrs.get("avancement") is not None and attrs["avancement"] > 100:
            raise serializers.ValidationError({"avancement": "Pourcentage entre 0 et 100."})
        if attrs.get("statut") == "REALISEE":
            attrs["avancement"] = 100
        return attrs


CHAMPS_PREPARATION = {"objet", "objectifs", "lieu", "moyens", "date_debut_prevue", "date_fin_prevue", "chef_mission", "contact"}
CHAMPS_TERRAIN = {"compte_rendu", "synthese_rapport", "rapport_final"}


class MissionViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = MissionSerializer
    permission_classes = [Acces]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = MissionAssistance.objects.select_related("entreprise", "contact", "chef_mission__user", "demande").annotate(
            nb_experts=Count("experts", filter=~Q(experts__statut="ANNULEE"), distinct=True))
        p = self.request.query_params
        if intervenant_seul(self.request.user):
            qs = _mes_missions(qs, self.request.user)
        if p.get("statut"):
            qs = qs.filter(statut=p["statut"])
        if p.get("entreprise"):
            qs = qs.filter(entreprise_id=p["entreprise"])
        if p.get("search"):
            qs = qs.filter(Q(objet__icontains=p["search"]) | Q(reference__icontains=p["search"]) | Q(entreprise__nom__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        _exiger(self.request, 2)
        serializer.save(reference=services._numero("MA", MissionAssistance, "reference"), statut="PREPARATION", cree_par=self.request.user)

    def perform_update(self, serializer):
        m = serializer.instance
        champs = set(serializer.validated_data)
        if m.statut in ("TERMINEE", "ANNULEE"):
            raise ValidationError({"detail": "Mission close : non modifiable."})
        if champs & CHAMPS_PREPARATION:
            _exiger(self.request, 2)
            if m.statut != "PREPARATION":
                raise ValidationError({"detail": "Ordre de mission soumis : les éléments de préparation ne sont plus modifiables."})
        if champs & CHAMPS_TERRAIN:
            _peut_animer(self.request, m)
            if m.statut not in ("EN_COURS", "RAPPORT"):
                raise ValidationError({"detail": "Compte rendu et rapport se saisissent pendant et après le terrain."})
        m = serializer.save()
        services._synchroniser_affectations(m)

    def retrieve(self, request, *args, **kwargs):
        m = self.get_object()
        data = self.get_serializer(m).data
        e = getattr(m, "enquete", None)
        data.update({
            "experts": [ExpertSerializer(a).data for a in m.experts.select_related("intervenant__user").order_by("statut", "-role")],
            "diagnostics": DiagnosticSerializer(m.diagnostics.select_related("realise_par"), many=True).data,
            "actions": ActionSerializer(m.actions.all(), many=True).data,
            "validation_om": _validation(m.instance_om), "validation_rapport": _validation(m.instance_rapport),
            "frais": {"id": m.dossier_frais_id, "numero": m.dossier_frais.numero, "statut": m.dossier_frais.get_statut_display(), "montant": m.dossier_frais.montant_estime}
            if m.dossier_frais_id else None,
            "enquete": {"envoyee_le": e.envoyee_le, "repondu_le": e.repondu_le, "destinataire": e.destinataire, "note_globale": e.note_globale, "note_qualite": e.note_qualite,
                        "note_delais": e.note_delais, "note_expertise": e.note_expertise, "recommanderait": e.recommanderait, "commentaire": e.commentaire} if e else None,
            "droits": {"gerer": _niv(request) >= 2, "animer": _niv(request) >= 2 or services.est_expert_de(request.user, m)},
        })
        return Response(data)

    def _ok(self, request, m, journal=None):
        if journal:
            journaliser(request, "UPDATE", m, changements=journal)
        return self.retrieve(request, pk=m.pk)

    @action(detail=True, methods=["post"])
    def experts(self, request, pk=None):
        from dfir_formateurs.models import FormateurDFIR

        _exiger(request, 2)
        m = self.get_object()
        f = FormateurDFIR.objects.filter(pk=request.data.get("intervenant"), actif=True).first()
        if f is None:
            raise ValidationError({"intervenant": "Intervenant introuvable."})
        a = services.ajouter_expert(m, f, request.data.get("role"), request.data.get("heures_prevues"), request.user)
        return self._ok(request, m, {"expert": f.nom_complet, "affectation": a.pk})

    @action(detail=True, methods=["post"], url_path=r"experts/(?P<affectation>\d+)/retirer")
    def retirer_expert(self, request, pk=None, affectation=None):
        _exiger(request, 2)
        m = self.get_object()
        if m.statut not in ("PREPARATION", "PLANIFIEE"):
            raise ValidationError({"detail": "Équipe figée une fois la mission commencée."})
        a = m.experts.filter(pk=affectation).first()
        if a is None:
            raise ValidationError({"detail": "Affectation introuvable."})
        a.statut = "ANNULEE"
        a.save(update_fields=["statut"])
        return self._ok(request, m, {"retire": a.intervenant.nom_complet})

    @action(detail=True, methods=["post"], url_path="soumettre-om")
    def soumettre_om(self, request, pk=None):
        _exiger(request, 2)
        m = services.soumettre_om(self.get_object(), request.user, request)
        return self._ok(request, m, {"statut": m.statut, "om": m.numero_om})

    @action(detail=True, methods=["post"])
    def demarrer(self, request, pk=None):
        m = self.get_object()
        _peut_animer(request, m)
        return self._ok(request, services.demarrer_mission(m), {"statut": "EN_COURS"})

    @action(detail=True, methods=["post"], url_path="fin-terrain")
    def fin_terrain(self, request, pk=None):
        m = self.get_object()
        _peut_animer(request, m)
        return self._ok(request, services.fin_terrain(m), {"statut": "RAPPORT"})

    @action(detail=True, methods=["post"], url_path="soumettre-rapport")
    def soumettre_rapport(self, request, pk=None):
        m = self.get_object()
        _peut_animer(request, m)
        return self._ok(request, services.soumettre_rapport(m, request.user, request), {"statut": "RAPPORT_VALIDATION"})

    @action(detail=True, methods=["post"])
    def annuler(self, request, pk=None):
        _exiger(request, 2)
        return self._ok(request, services.annuler_mission(self.get_object(), request.data.get("motif", "")), {"statut": "ANNULEE", "motif": request.data.get("motif", "")})

    @action(detail=True, methods=["post"])
    def frais(self, request, pk=None):
        _exiger(request, 2)
        m, message = services.demander_frais(self.get_object(), request.user, request.data.get("montant"), request.data.get("detail", ""), request)
        journaliser(request, "CREATE", m, changements={"frais": m.dossier_frais.numero})
        r = self.retrieve(request, pk=m.pk)
        r.data["message"] = message
        return r

    @action(detail=True, methods=["post"], url_path="envoyer-enquete")
    def envoyer_enquete(self, request, pk=None):
        _exiger(request, 2)
        m = self.get_object()
        e = services.envoyer_enquete(m)
        return self._ok(request, m, {"enquete": e.destinataire})

    @action(detail=True, methods=["get"], url_path="ordre-mission")
    def ordre_mission(self, request, pk=None):
        m = self.get_object()
        r = HttpResponse(documents.ordre_mission_pdf(m), content_type="application/pdf")
        r["Content-Disposition"] = f'inline; filename="ordre-mission-{m.numero_om or m.reference}.pdf"'
        return r


class _ParMission(AuditMixin, viewsets.ModelViewSet):
    permission_classes = [Acces]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.query_params.get("mission"):
            qs = qs.filter(mission_id=self.request.query_params["mission"])
        if intervenant_seul(self.request.user):
            qs = qs.filter(mission__in=_mes_missions(MissionAssistance.objects.all(), self.request.user))
        return qs

    def _controle(self, m):
        _peut_animer(self.request, m)
        if m.statut in ("ANNULEE",) or (m.statut == "TERMINEE" and not self.apres_cloture):
            raise ValidationError({"detail": "Mission close."})

    apres_cloture = False

    def perform_create(self, serializer):
        self._controle(serializer.validated_data["mission"])
        self.enregistrer(serializer)

    def perform_update(self, serializer):
        self._controle(serializer.instance.mission)
        serializer.save()

    def perform_destroy(self, instance):
        self._controle(instance.mission)
        instance.delete()

    def enregistrer(self, serializer):
        serializer.save()


class DiagnosticViewSet(_ParMission):
    queryset = DiagnosticMission.objects.select_related("realise_par")
    serializer_class = DiagnosticSerializer

    def enregistrer(self, serializer):
        serializer.save(realise_par=self.request.user)


class ActionViewSet(_ParMission):
    """Le plan d'amélioration se suit aussi après la clôture (évaluation de l'efficacité avec l'entreprise)."""

    queryset = ActionAmelioration.objects.all()
    serializer_class = ActionSerializer
    apres_cloture = True


# ====================================================================== Tableau, références, enquête publique
class TableauView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        a = request.query_params.get("annee")
        return Response(services.tableau_de_bord(int(a) if a else None))


class ReferencesView(APIView):
    permission_classes = [Acces]

    def get(self, request):
        from dfir_formateurs.models import FormateurDFIR
        from dfir_socle.models import Referentiel
        from referentiels.models import Tiers

        niv = _niv(request)
        base = {"niveau": niv, "intervenant_id": getattr(getattr(request.user, "formateur_dfir", None), "pk", None)}
        if niv < 1:
            return Response({**base, "entreprises": [], "intervenants": [], "types": [], "domaines": [], "tiers": []})
        return Response({
            **base,
            "entreprises": [{"id": e.pk, "nom": e.nom, "contacts": [{"id": c.pk, "nom": c.nom, "fonction": c.fonction} for c in e.contacts.all()]}
                            for e in EntrepriseDFIR.objects.filter(actif=True).prefetch_related("contacts")],
            "intervenants": [{"id": f.pk, "nom": f.nom_complet, "type": f.type_intervenant, "categorie": f.categorie, "specialite": f.specialite}
                             for f in FormateurDFIR.objects.filter(actif=True).select_related("user")],
            "types": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel="CATEGORIE_PRESTATION", actif=True)],
            "domaines": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel__in=["DOMAINE_FORMATION", "DOMAINE_RECHERCHE"], actif=True)],
            "tiers": [{"id": t.pk, "nom": t.raison_sociale} for t in Tiers.objects.filter(type_tiers__in=["CLIENT", "FOURNISSEUR_CLIENT"])[:500]],
        })


class EnquetePubliqueView(APIView):
    """Enquête de satisfaction de fin de mission : lien unique, sans compte."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def _get(self, token):
        e = EnqueteSatisfaction.objects.select_related("mission__entreprise").filter(token=token).first()
        if e is None:
            raise ValidationError({"detail": "Lien invalide."})
        return e

    def get(self, request, token):
        e = self._get(token)
        m = e.mission
        return Response({"mission": m.reference, "objet": m.objet, "entreprise": m.entreprise.nom, "fin": m.date_fin, "deja_repondu": e.repondu_le is not None})

    def post(self, request, token):
        services.repondre_enquete(self._get(token), request.data)
        return Response({"detail": "Merci pour votre réponse."})
