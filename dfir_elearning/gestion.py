"""API du Lot 8 DFIR.
- /api/dfir/elearning/gestion/ : équipe pédagogique, matrice DFIR module LMS (1 consultation, 2 saisie, 3 validation).
- /api/dfir/elearning/apprenant/ : comptes participants (espace e-learning), limités aux formations où ils sont inscrits."""
from django.db import transaction
from django.db.models import Count, Q
from rest_framework import mixins, permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from dfir_formations.models import Formation
from dfir_socle import services as socle
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import ChoixQuestion, ClasseVirtuelle, FilForum, Lecon, MessageForum, ModuleCours, QuestionQuiz, Quiz, RessourcePedagogique, VersionRessource

MODULE = "LMS"


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


def _niv(request):
    return socle.niveau(request.user, MODULE)


def _exiger(request, n):
    if _niv(request) < n:
        raise PermissionDenied("Droits insuffisants sur le module Ressources pédagogiques et LMS.")


class Gestion(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and socle.peut(u, MODULE, 1 if request.method in permissions.SAFE_METHODS else 2))


class Apprenant(permissions.BasePermission):
    def has_permission(self, request, view):
        u = request.user
        return bool(u and u.is_authenticated and hasattr(u, "participant_dfir_profile"))


# ====================================================================== Bibliothèque
class VersionSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    depose_par_nom = serializers.SerializerMethodField()
    valide_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = VersionRessource
        fields = ["id", "numero", "fichier", "url", "commentaire", "statut", "statut_libelle", "depose_par_nom", "valide_par_nom", "valide_le", "motif", "telechargements", "created_at"]

    def get_depose_par_nom(self, o):
        return _nom(o.depose_par)

    def get_valide_par_nom(self, o):
        return _nom(o.valide_par)


class RessourceSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_ressource_display", read_only=True)
    domaine_libelle = serializers.CharField(source="domaine.libelle", read_only=True, default=None)
    formations_titres = serializers.SerializerMethodField()
    auteur_nom = serializers.SerializerMethodField()
    en_vigueur = serializers.SerializerMethodField()
    a_valider = serializers.SerializerMethodField()

    class Meta:
        model = RessourcePedagogique
        fields = ["id", "code", "titre", "type_ressource", "type_libelle", "description", "domaine", "domaine_libelle", "formations", "formations_titres", "diffusion",
                  "auteur_nom", "archivee", "en_vigueur", "a_valider", "created_at"]
        read_only_fields = ["created_at"]

    def get_formations_titres(self, o):
        return [f.titre for f in o.formations.all()]

    def get_auteur_nom(self, o):
        return _nom(o.auteur)

    def get_en_vigueur(self, o):
        v = next((x for x in o.versions.all() if x.statut == "VALIDEE"), None)
        return {"id": v.pk, "numero": v.numero, "telechargements": v.telechargements} if v else None

    def get_a_valider(self, o):
        return any(x.statut == "A_VALIDER" for x in o.versions.all())

    def validate_code(self, v):
        return v.strip().upper()


class RessourceViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = RessourceSerializer
    permission_classes = [Gestion]
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        qs = RessourcePedagogique.objects.select_related("domaine", "auteur").prefetch_related("formations", "versions")
        p = self.request.query_params
        if p.get("type"):
            qs = qs.filter(type_ressource=p["type"])
        if p.get("formation"):
            qs = qs.filter(formations=p["formation"])
        if p.get("a_valider") == "1":
            qs = qs.filter(versions__statut="A_VALIDER").distinct()
        if p.get("archivee") != "1":
            qs = qs.filter(archivee=False)
        if p.get("search"):
            qs = qs.filter(Q(titre__icontains=p["search"]) | Q(code__icontains=p["search"]))
        return qs

    def perform_create(self, serializer):
        serializer.save(auteur=self.request.user)

    def retrieve(self, request, *args, **kwargs):
        r = self.get_object()
        data = self.get_serializer(r).data
        data["versions"] = VersionSerializer(r.versions.select_related("depose_par", "valide_par"), many=True, context={"request": request}).data
        data["utilisations"] = {"lecons": r.lecons.count(), "classes": r.classes_virtuelles.count()}
        data["droits"] = {"saisir": _niv(request) >= 2, "valider": _niv(request) >= 3}
        return Response(data)

    @action(detail=True, methods=["post"])
    def versions(self, request, pk=None):
        r = self.get_object()
        v = services.nouvelle_version(r, request.user, request.FILES.get("fichier"), request.data.get("url", ""), request.data.get("commentaire", ""))
        journaliser(request, "CREATE", v, changements={"ressource": r.code, "version": v.numero})
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"], url_path=r"versions/(?P<version>\d+)/soumettre")
    def soumettre(self, request, pk=None, version=None):
        v = VersionRessource.objects.filter(pk=version, ressource_id=pk).first() or self._absente()
        services.soumettre_version(v)
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"], url_path=r"versions/(?P<version>\d+)/decider")
    def decider(self, request, pk=None, version=None):
        _exiger(request, 3)
        v = VersionRessource.objects.filter(pk=version, ressource_id=pk).first() or self._absente()
        services.decider_version(v, request.user, bool(request.data.get("valider")), request.data.get("motif", ""))
        journaliser(request, "VALIDATE" if v.statut == "VALIDEE" else "REJECT", v, changements={"motif": v.motif})
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["get"])
    def ouvrir(self, request, pk=None):
        r = self.get_object()
        lien = services.lien_ressource(r, compter=True)
        if not lien:
            raise ValidationError({"detail": "Aucune version validée."})
        return Response({"url": request.build_absolute_uri(lien) if lien.startswith("/") else lien})

    def _absente(self):
        raise ValidationError({"detail": "Version introuvable."})


# ====================================================================== Cours : modules, leçons, quiz
class ModuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = ModuleCours
        fields = ["id", "formation", "titre", "description", "ordre"]


class LeconSerializer(serializers.ModelSerializer):
    ressource_titre = serializers.CharField(source="ressource.titre", read_only=True, default=None)
    nb_vues = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Lecon
        fields = ["id", "formation", "module", "titre", "description", "type_contenu", "url_contenu", "texte_contenu", "ressource", "ressource_titre", "ordre", "duree_minutes",
                  "publiee", "nb_vues"]

    def validate(self, attrs):
        g = lambda k: attrs.get(k, getattr(self.instance, k, None))  # noqa: E731
        if g("module") and g("module").formation_id != g("formation").pk:
            raise serializers.ValidationError({"module": "Module d'un autre cours."})
        if not (g("url_contenu") or g("texte_contenu") or g("ressource")):
            raise serializers.ValidationError("Indiquer un lien, un texte ou une ressource de la bibliothèque.")
        return attrs


class ChoixSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)

    class Meta:
        model = ChoixQuestion
        fields = ["id", "libelle", "correct", "ordre"]


class QuestionSerializer(serializers.ModelSerializer):
    choix = ChoixSerializer(many=True)

    class Meta:
        model = QuestionQuiz
        fields = ["id", "quiz", "enonce", "type_question", "points", "explication", "ordre", "choix"]

    def validate(self, attrs):
        if attrs.get("type_question") == "VRAI_FAUX" and len(attrs.get("choix", [])) != 2:
            raise serializers.ValidationError("Une question vrai/faux a deux choix.")
        return attrs

    @transaction.atomic
    def create(self, data):
        choix = data.pop("choix")
        q = QuestionQuiz.objects.create(**data)
        for i, c in enumerate(choix, 1):
            c.pop("id", None)
            ChoixQuestion.objects.create(question=q, **{"ordre": i, **c})
        return q

    @transaction.atomic
    def update(self, q, data):
        choix = data.pop("choix", None)
        for k, v in data.items():
            setattr(q, k, v)
        q.save()
        if choix is not None:
            q.choix.all().delete()
            for i, c in enumerate(choix, 1):
                c.pop("id", None)
                ChoixQuestion.objects.create(question=q, **{"ordre": i, **c})
        return q


class QuizSerializer(serializers.ModelSerializer):
    nb_questions = serializers.IntegerField(read_only=True, default=0)
    nb_tentatives = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Quiz
        fields = ["id", "formation", "module", "titre", "consignes", "ordre", "seuil_reussite", "tentatives_max", "publie", "nb_questions", "nb_tentatives"]
        read_only_fields = ["publie"]

    def validate_seuil_reussite(self, v):
        if v is not None and v > 100:
            raise serializers.ValidationError("Pourcentage entre 0 et 100.")
        return v


class _ContenuCours(AuditMixin, viewsets.ModelViewSet):
    permission_classes = [Gestion]

    def get_queryset(self):
        qs = super().get_queryset()
        f = self.request.query_params.get("formation")
        return qs.filter(formation_id=f) if f else qs


class ModuleViewSet(_ContenuCours):
    queryset = ModuleCours.objects.all()
    serializer_class = ModuleSerializer


class LeconGestionViewSet(_ContenuCours):
    queryset = Lecon.objects.select_related("ressource").annotate(nb_vues=Count("progressions", filter=Q(progressions__vu=True)))
    serializer_class = LeconSerializer


class QuizViewSet(_ContenuCours):
    queryset = Quiz.objects.annotate(nb_questions=Count("questions", distinct=True), nb_tentatives=Count("tentatives", distinct=True))
    serializer_class = QuizSerializer

    def perform_update(self, serializer):
        if serializer.instance.publie and serializer.instance.tentatives.exists() and set(serializer.validated_data) - {"consignes", "tentatives_max", "ordre", "module"}:
            raise ValidationError({"detail": "Quiz déjà passé par des apprenants : seuls les consignes, l'ordre et le nombre de tentatives restent modifiables."})
        serializer.save()

    def retrieve(self, request, *args, **kwargs):
        q = self.get_object()
        data = self.get_serializer(q).data
        data["questions"] = QuestionSerializer(q.questions.prefetch_related("choix"), many=True).data
        data["resultats"] = [{"participant": str(t.participant), "score": t.score, "reussi": t.reussi, "date": t.created_at}
                             for t in q.tentatives.select_related("participant")[:200]]
        return Response(data)

    @action(detail=True, methods=["post"])
    def publier(self, request, pk=None):
        services.publier_quiz(self.get_object())
        return self.retrieve(request, pk=pk)

    @action(detail=True, methods=["post"])
    def depublier(self, request, pk=None):
        q = self.get_object()
        q.publie = False
        q.save(update_fields=["publie"])
        return self.retrieve(request, pk=pk)


class QuestionViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = QuestionSerializer
    permission_classes = [Gestion]

    def get_queryset(self):
        qs = QuestionQuiz.objects.prefetch_related("choix")
        q = self.request.query_params.get("quiz")
        return qs.filter(quiz_id=q) if q else qs

    def _controle(self, quiz):
        if quiz.tentatives.exists():
            raise ValidationError({"detail": "Quiz déjà passé par des apprenants : créer un nouveau quiz plutôt que modifier ses questions."})

    def perform_create(self, serializer):
        self._controle(serializer.validated_data["quiz"])
        serializer.save()

    def perform_update(self, serializer):
        self._controle(serializer.instance.quiz)
        serializer.save()

    def perform_destroy(self, instance):
        self._controle(instance.quiz)
        instance.delete()


class CoursViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Les formations du catalogue vues comme des cours en ligne."""

    permission_classes = [Gestion]

    def get_queryset(self):
        return Formation.objects.filter(actif=True).annotate(nb_lecons=Count("lecons", distinct=True), nb_modules=Count("modules", distinct=True),
                                                             nb_quiz=Count("quiz", distinct=True), nb_fils=Count("fils_forum", distinct=True))

    def list(self, request):
        return Response([{"id": f.pk, "titre": f.titre, "reference": f.reference, "modalite": f.get_modalite_display(), "nb_lecons": f.nb_lecons, "nb_modules": f.nb_modules,
                          "nb_quiz": f.nb_quiz, "nb_fils": f.nb_fils} for f in self.get_queryset()])

    def retrieve(self, request, pk=None):
        f = self.get_object()
        return Response({
            "id": f.pk, "titre": f.titre, "reference": f.reference,
            "modules": ModuleSerializer(f.modules.all(), many=True).data,
            "lecons": LeconSerializer(LeconGestionViewSet.queryset.filter(formation=f), many=True).data,
            "quiz": QuizSerializer(QuizViewSet.queryset.filter(formation=f), many=True).data,
            "apprenants": services.suivi_apprenants(f),
            "droits": {"saisir": _niv(request) >= 2, "valider": _niv(request) >= 3},
        })


# ====================================================================== Classes virtuelles
class ClasseSerializer(serializers.ModelSerializer):
    session_libelle = serializers.SerializerMethodField()
    supports_titres = serializers.SerializerMethodField()
    provider_libelle = serializers.CharField(source="get_provider_display", read_only=True)

    class Meta:
        model = ClasseVirtuelle
        fields = ["id", "session", "session_libelle", "titre", "description", "provider", "provider_libelle", "date_debut", "date_fin", "join_url", "supports", "supports_titres",
                  "enregistrement_url", "compte_rendu", "invitations_le"]
        read_only_fields = ["invitations_le"]

    def get_session_libelle(self, o):
        return f"{o.session.code or o.session_id} · {o.session.formation.titre}"

    def get_supports_titres(self, o):
        return [r.titre for r in o.supports.all()]


class ClasseViewSet(AuditMixin, viewsets.ModelViewSet):
    serializer_class = ClasseSerializer
    permission_classes = [Gestion]

    def get_queryset(self):
        qs = ClasseVirtuelle.objects.select_related("session__formation").prefetch_related("supports")
        p = self.request.query_params
        if p.get("a_venir") == "1":
            from django.utils import timezone

            qs = qs.filter(date_debut__gte=timezone.now()).order_by("date_debut")
        if p.get("formation"):
            qs = qs.filter(session__formation_id=p["formation"])
        return qs

    @action(detail=True, methods=["post"])
    def inviter(self, request, pk=None):
        r = services.inviter(self.get_object())
        journaliser(request, "UPDATE", self.get_object(), changements={"invitations": r["envoyes"]})
        return Response(r)


# ====================================================================== Forum (équipe pédagogique et apprenants)
class MessageSerializer(serializers.ModelSerializer):
    auteur_nom = serializers.SerializerMethodField()
    contenu = serializers.SerializerMethodField()

    class Meta:
        model = MessageForum
        fields = ["id", "auteur_nom", "contenu", "reponse_acceptee", "masque", "motif_masquage", "created_at"]

    def get_auteur_nom(self, o):
        return services.nom_auteur(o.auteur)

    def get_contenu(self, o):
        if o.masque and not self.context.get("moderateur"):
            return "Message masqué par la modération."
        return o.contenu


def _fil_data(fil, request, moderateur, avec_messages=True):
    msgs = fil.messages.select_related("auteur__participant_dfir_profile")
    return {"id": fil.pk, "formation": fil.formation_id, "type_fil": fil.type_fil, "type_libelle": fil.get_type_fil_display(), "titre": fil.titre,
            "auteur_nom": services.nom_auteur(fil.auteur), "est_auteur": fil.auteur_id == request.user.pk, "epingle": fil.epingle, "ferme": fil.ferme, "resolu": fil.resolu,
            "created_at": fil.created_at, "dernier_message_le": fil.dernier_message_le, "nb_messages": msgs.count(),
            "messages": MessageSerializer(msgs, many=True, context={"moderateur": moderateur}).data if avec_messages else None}


def _liste_fils(formation_id, request, moderateur):
    return [_fil_data(f, request, moderateur, avec_messages=False) for f in FilForum.objects.filter(formation_id=formation_id).select_related("auteur__participant_dfir_profile")]


def _ouvrir_fil(request, formation_id, moderateur):
    d = request.data
    typ = d.get("type_fil") or "QUESTION"
    if typ == "ANNONCE" and not moderateur:
        raise PermissionDenied("Les annonces sont publiées par l'équipe pédagogique.")
    if typ not in dict(FilForum.TYPES):
        raise ValidationError({"type_fil": "Type inconnu."})
    if not (d.get("titre") or "").strip() or not (d.get("contenu") or "").strip():
        raise ValidationError({"detail": "Titre et message obligatoires."})
    with transaction.atomic():
        fil = FilForum.objects.create(formation_id=formation_id, type_fil=typ, titre=d["titre"].strip()[:255], auteur=request.user, epingle=typ == "ANNONCE")
        services.poster(fil, request.user, d["contenu"])
    return fil


class ForumGestionView(APIView):
    """GET ?formation= : fils ; POST {formation, type_fil, titre, contenu} ; modération par l'équipe pédagogique (niveau saisie)."""

    permission_classes = [Gestion]

    def get(self, request):
        f = request.query_params.get("formation")
        if request.query_params.get("fil"):
            fil = FilForum.objects.get(pk=request.query_params["fil"])
            return Response(_fil_data(fil, request, True))
        if not f:
            return Response([{"formation": x.pk, "titre": x.titre, "fils": x.n, "sans_reponse": x.ouvertes}
                             for x in Formation.objects.annotate(n=Count("fils_forum"), ouvertes=Count("fils_forum", filter=Q(fils_forum__type_fil="QUESTION", fils_forum__resolu=False))).filter(n__gt=0)])
        return Response(_liste_fils(f, request, True))

    def post(self, request):
        d = request.data
        if d.get("action"):
            return self._moderer(request, d)
        if d.get("fil"):
            fil = FilForum.objects.get(pk=d["fil"])
            services.poster(fil, request.user, d.get("contenu"))
            return Response(_fil_data(fil, request, True), status=201)
        fil = _ouvrir_fil(request, d.get("formation"), True)
        return Response(_fil_data(fil, request, True), status=201)

    def _moderer(self, request, d):
        a = d["action"]
        if a in ("masquer", "afficher", "accepter"):
            m = MessageForum.objects.select_related("fil").get(pk=d.get("message"))
            if a == "accepter":
                services.accepter_reponse(m, request.user, True)
            else:
                if a == "masquer" and not (d.get("motif") or "").strip():
                    raise ValidationError({"motif": "Motif de masquage obligatoire."})
                m.masque, m.motif_masquage, m.masque_par = a == "masquer", (d.get("motif") or "")[:255] if a == "masquer" else "", request.user if a == "masquer" else None
                m.save(update_fields=["masque", "motif_masquage", "masque_par"])
                journaliser(request, "UPDATE", m, changements={"moderation": a, "motif": m.motif_masquage})
            fil = m.fil
        else:
            fil = FilForum.objects.get(pk=d.get("fil"))
            champ = {"fermer": ("ferme", True), "rouvrir": ("ferme", False), "epingler": ("epingle", True), "desepingler": ("epingle", False)}.get(a)
            if champ is None:
                raise ValidationError({"action": "Action inconnue."})
            setattr(fil, champ[0], champ[1])
            fil.save(update_fields=[champ[0]])
        return Response(_fil_data(fil, request, True))


# ====================================================================== Espace apprenant
class CoursApprenantView(APIView):
    """Cours structuré (modules, leçons, quiz) d'une formation à laquelle le participant est inscrit, avec sa progression."""

    permission_classes = [Apprenant]

    def get(self, request, formation_id):
        p = request.user.participant_dfir_profile
        if not services.acces(p, formation_id):
            raise PermissionDenied("Vous n'êtes pas inscrit à cette formation.")
        f = Formation.objects.get(pk=formation_id)
        pr = services.progression(p, f)
        quiz = []
        for q in Quiz.objects.filter(formation=f, publie=True).annotate(nb_questions=Count("questions")):
            ts = list(q.tentatives.filter(participant=p))
            quiz.append({"id": q.pk, "titre": q.titre, "module": q.module_id, "consignes": q.consignes, "nb_questions": q.nb_questions, "seuil_reussite": q.seuil_reussite,
                         "tentatives": len(ts), "tentatives_restantes": services.tentatives_restantes(q, p),
                         "meilleur_score": max((float(t.score) for t in ts), default=None), "reussi": any(t.reussi for t in ts) if q.seuil_reussite is not None and ts else None})
        lecons = [{"id": l.pk, "module": l.module_id, "titre": l.titre, "ressource": l.ressource_id, "ressource_titre": l.ressource.titre if l.ressource_id else None}
                  for l in Lecon.objects.filter(formation=f, publiee=True).select_related("ressource")]
        return Response({"formation": {"id": f.pk, "titre": f.titre}, "modules": ModuleSerializer(f.modules.all(), many=True).data, "lecons": lecons, "quiz": quiz, "progression": pr})


class QuizApprenantView(APIView):
    permission_classes = [Apprenant]

    def _quiz(self, request, pk):
        q = Quiz.objects.filter(pk=pk, publie=True).first()
        if q is None or not services.acces(request.user.participant_dfir_profile, q.formation_id):
            raise PermissionDenied("Quiz indisponible.")
        return q

    def get(self, request, pk):
        q = self._quiz(request, pk)
        return Response({"id": q.pk, "titre": q.titre, "consignes": q.consignes, "seuil_reussite": q.seuil_reussite,
                         "tentatives_restantes": services.tentatives_restantes(q, request.user.participant_dfir_profile),
                         "questions": [{"id": x.pk, "enonce": x.enonce, "type_question": x.type_question, "points": x.points,
                                        "choix": [{"id": c.pk, "libelle": c.libelle} for c in x.choix.all()]} for x in q.questions.prefetch_related("choix")]})

    def post(self, request, pk):
        q = self._quiz(request, pk)
        t, detail = services.corriger(q, request.user.participant_dfir_profile, request.data.get("reponses") or {})
        return Response({"score": t.score, "points": t.points, "points_max": t.points_max, "reussi": t.reussi, "detail": detail,
                         "tentatives_restantes": services.tentatives_restantes(q, request.user.participant_dfir_profile)})


class RessourceApprenantView(APIView):
    """Ouvre la version validée d'une ressource rattachée à une leçon d'un cours suivi (le téléchargement est compté)."""

    permission_classes = [Apprenant]

    def get(self, request, pk):
        p = request.user.participant_dfir_profile
        r = RessourcePedagogique.objects.filter(pk=pk, diffusion="APPRENANTS", archivee=False).first()
        mes = services.formations_du_participant(p)
        if r is None or not (set(r.formations.values_list("pk", flat=True)) | set(r.lecons.values_list("formation_id", flat=True))) & mes:
            raise PermissionDenied("Ressource indisponible.")
        lien = services.lien_ressource(r, compter=True)
        if not lien:
            raise ValidationError({"detail": "Ressource en cours de validation."})
        return Response({"url": request.build_absolute_uri(lien) if lien.startswith("/") else lien})


class ForumApprenantView(APIView):
    permission_classes = [Apprenant]

    def _formation(self, request, formation_id):
        if not services.acces(request.user.participant_dfir_profile, int(formation_id)):
            raise PermissionDenied("Vous n'êtes pas inscrit à cette formation.")

    def get(self, request, formation_id):
        self._formation(request, formation_id)
        if request.query_params.get("fil"):
            fil = FilForum.objects.get(pk=request.query_params["fil"], formation_id=formation_id)
            return Response(_fil_data(fil, request, False))
        return Response(_liste_fils(formation_id, request, False))

    def post(self, request, formation_id):
        self._formation(request, formation_id)
        d = request.data
        if d.get("accepter"):
            m = MessageForum.objects.select_related("fil").get(pk=d["accepter"], fil__formation_id=formation_id)
            services.accepter_reponse(m, request.user, False)
            return Response(_fil_data(m.fil, request, False))
        if d.get("fil"):
            fil = FilForum.objects.get(pk=d["fil"], formation_id=formation_id)
            services.poster(fil, request.user, d.get("contenu"))
            return Response(_fil_data(fil, request, False), status=201)
        fil = _ouvrir_fil(request, formation_id, False)
        return Response(_fil_data(fil, request, False), status=201)


# ====================================================================== Tableau et références
class TableauView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        return Response(services.tableau_de_bord())


class ReferencesView(APIView):
    permission_classes = [Gestion]

    def get(self, request):
        from dfir_formations.models import SessionFormation
        from dfir_socle.models import Referentiel

        return Response({
            "niveau": _niv(request),
            "formations": [{"id": f.pk, "titre": f.titre} for f in Formation.objects.filter(actif=True)],
            "domaines": [{"id": r.pk, "libelle": r.libelle} for r in Referentiel.objects.filter(type_referentiel="DOMAINE_FORMATION", actif=True)],
            "ressources": [{"id": r.pk, "libelle": f"{r.code} · {r.titre}", "en_vigueur": r.versions.filter(statut="VALIDEE").exists()}
                           for r in RessourcePedagogique.objects.filter(archivee=False).prefetch_related("versions")],
            "sessions": [{"id": s.pk, "libelle": f"{s.code or s.pk} · {s.formation.titre}"} for s in SessionFormation.objects.exclude(statut__in=("ANNULEE",)).select_related("formation")[:300]],
        })
