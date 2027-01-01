import csv
import re
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.formats import date_format
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import generic

from .forms import CrateForm, CrateTemplateForm, ItemForm
from .history import Contents, recording, restore, revisions_of, snapshot
from .labels import (
    EXTRA_LABELS, FONTS, TEXT_MAX_LENGTH, TEXT_MAX_LINES, blank_label_png, clean_text, extra_label, extra_label_png, label_png, labels_pdf, labels_ql_raster, public_url, ql_raster,
)
from members.models import Member

from .models import DEV_NULL_CODE, Crate, CrateTemplate, Item, Location, Photo, Tag, normalize_code
from .photos import PhotoError, card_tile
from .signs import qr_content, qr_svg, sign_context
from .reminders import make_plan, send_reminders


def manifest(request):
    """Web app manifest: lets c-logistics be installed on the phone as an app.

    Available without login because the browser loads it without a session.
    """
    def icon(name, size, purpose='any'):
        return {'src': static(f'crates/icons/{name}'), 'sizes': f'{size}x{size}', 'type': 'image/png', 'purpose': purpose}

    data = {
        'id': '/',
        'name': 'c-base cargo crates',
        'short_name': 'crates',
        'description': 'Verwaltung der c-base cargo crates',
        'lang': 'de',
        'start_url': '/',
        # Everything under the address belongs to the app – including /<ID> from QR code and NFC tag.
        'scope': '/',
        'display': 'standalone',
        'background_color': '#060606',
        'theme_color': '#060606',
        'icons': [
            icon('icon-192.png', 192),
            icon('icon-512.png', 512),
            icon('maskable-512.png', 512, 'maskable'),
        ],
        # long press on the app icon: straight to the scanner
        'shortcuts': [
            {
                'name': 'QR-Code scannen', 'short_name': 'Scannen', 'url': reverse('crates:scan'),
                'icons': [icon('icon-192.png', 192)],
            },
        ],
    }
    return JsonResponse(data, content_type='application/manifest+json')


def label_hosts(request):
    """The hosts a label may point to, for the scanner in the browser."""
    # Labels carry PUBLIC_BASE_URL; without it, the address the app is opened under.
    hosts = {request.get_host()}
    if settings.PUBLIC_BASE_URL:
        hosts.add(urlsplit(settings.PUBLIC_BASE_URL).netloc)
    return ' '.join(sorted(hosts))


# Scan modes: scanning one crate after the other, and each gets the same treatment
# instead of being opened. A new mode is one more entry; its key is the ?mode= of
# the address. What a mode does:
#   add / remove   tags every scanned crate gets or loses (tags to add are created if missing),
#                  with done / already as what the scanner says after a scan that changed
#                  something / changed nothing
#   choose_tags    the tags and whether they are set or removed are chosen on the page
#                  (?tag=transport:1&action=add), from the fixed selection
#   select         nothing changes; the scanned crates are collected for the list
SCAN_MODES = {
    'verladen': {
        'title': 'Verladen',
        'description': 'Jede gescannte Crate bekommt das Tag status:verladen.',
        'add': ['status:verladen'],
        'remove': [],
        'done': 'verladen',
        'already': 'war schon verladen',
    },
    'entladen': {
        'title': 'Entladen',
        'description': 'Jede gescannte Crate verliert das Tag status:verladen.',
        'add': [],
        'remove': ['status:verladen'],
        'done': 'entladen',
        'already': 'war nicht verladen',
    },
    'tagging': {
        'title': 'Tagging',
        'description': 'Jede gescannte Crate bekommt die gewählten Tags gesetzt oder entfernt.',
        'choose_tags': True,
    },
    'auswaehlen': {
        'title': 'Auswählen',
        'description': 'Die gescannten Crates werden gesammelt und lassen sich in die Liste übernehmen, etwa um Labels oder Karten zu drucken. Geändert wird nichts.',
        'select': True,
    },
}


class ScanView(LoginRequiredMixin, generic.TemplateView):
    """Scans the QR code of a label with the camera: /scan/

    Without a mode the crate that was read is opened. In a scan mode
    (/scan/?mode=verladen, see SCAN_MODES) the page stays, reads NFC tags as well
    where the browser can, and posts every ID that was read back to its own
    address; the answer is JSON and says what happened.

    Reading happens in the browser (see scan.js); the server only says which
    hosts a label may point to.
    """

    template_name = 'crates/scan.html'

    def dispatch(self, request, *args, **kwargs):
        self.mode_key = request.GET.get('mode', '')
        if self.mode_key and self.mode_key not in SCAN_MODES:
            raise Http404('Diesen Scan-Modus gibt es nicht.')
        self.mode = SCAN_MODES.get(self.mode_key)
        # Tagging: what is chosen in the address. Without tags there is nothing to scan for yet.
        self.chosen, self.removing, self.problem = [], request.GET.get('action') == 'remove', ''
        if self.mode and self.mode.get('choose_tags'):
            self.chosen = [tag for tag in map(Tag.find, selected_tags(request)) if tag]
            if not self.chosen:
                self.problem = 'Erst die Tags wählen, dann startet die Kamera.'
            elif not self.removing and Tag.clashing(self.chosen):
                self.problem = 'Pro Bereich geht nur ein Tag. Bitte eines davon herausnehmen.'
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['label_hosts'] = label_hosts(self.request)
        context['mode'] = self.mode
        context['mode_key'] = self.mode_key
        context['modes'] = [{'key': key, **mode} for key, mode in SCAN_MODES.items()]
        if self.mode:
            context['problem'] = self.problem
            # where scan.js posts what it read: this page, with everything chosen on it
            context['action_url'] = self.request.get_full_path()
            if self.mode.get('choose_tags'):
                context['tags'] = Tag.objects.all()
                context['chosen_tags'] = [str(tag) for tag in self.chosen]
                context['removing'] = self.removing
        return context

    def change(self, crate):
        """Does to the crate what the mode says; returns whether it changed and the word for the scanner."""
        mode = self.mode
        if mode.get('select'):
            return True, 'ausgewählt'
        present = set(crate.tags.all())
        if mode.get('choose_tags'):
            wanted = [] if self.removing else self.chosen
            unwanted = self.chosen if self.removing else []
        else:
            wanted = [Tag.objects.get_or_create(scope=scope, value=value)[0] for scope, value in map(Tag.parse, mode['add'])]
            unwanted = [tag for tag in map(Tag.find, mode['remove']) if tag]
        add = [tag for tag in wanted if tag not in present]
        # a tag that is set replaces what the crate carries in its scope
        scopes = {tag.scope for tag in wanted}
        remove = [tag for tag in present if tag not in wanted and tag.scope in scopes]
        remove += [tag for tag in unwanted if tag in present and tag not in remove]
        changes = []
        if add:
            changes.append('Tags gesetzt: ' + ', '.join(str(tag) for tag in add))
        if remove:
            changes.append('Tags entfernt: ' + ', '.join(sorted(str(tag) for tag in remove)))
        if changes:
            with recording(self.request.user, f'Scan „{mode["title"]}“ – {"; ".join(changes)}', crate):
                crate.tags.add(*add)
                crate.tags.remove(*remove)
        if mode.get('choose_tags'):
            shown = ', '.join(str(tag) for tag in self.chosen)
            done = f'{shown} entfernt' if self.removing else f'{shown} gesetzt'
            already = f'hatte {shown} nicht' if self.removing else f'hatte {shown} schon'
        else:
            done, already = mode['done'], mode['already']
        return bool(changes), done if changes else already

    def post(self, request, *args, **kwargs):
        if self.mode is None:
            return JsonResponse({'ok': False, 'message': 'Es ist kein Scan-Modus gewählt.'}, status=400)
        if self.problem:
            return JsonResponse({'ok': False, 'message': self.problem}, status=400)
        code = request.POST.get('code', '')
        if not re.fullmatch(r'[0-9A-Fa-f]{1,4}', code):
            return JsonResponse({'ok': False, 'message': 'Das ist keine ID einer Crate.'}, status=400)
        code = normalize_code(code)
        crate = Crate.objects.filter(code=code).first()
        if crate is None:
            return JsonResponse({'ok': False, 'message': f'Die Crate {code} gibt es nicht.'}, status=404)
        changed, message = self.change(crate)
        return JsonResponse({'ok': True, 'code': crate.code, 'name': crate.name, 'changed': changed, 'message': message})


class CrateLookupMixin:
    """Finds the crate by the ID in the URL, case-insensitively."""

    model = Crate

    def get_object(self, queryset=None):
        return get_object_or_404(self.get_queryset(), code=normalize_code(self.kwargs['code']))


def picked_codes(request):
    """The IDs the list is narrowed to (?c=0001&c=0002), e.g. the crates just created together."""
    return {normalize_code(code) for code in request.GET.getlist('c') if re.fullmatch(r'[0-9A-Fa-f]{1,4}', code)}


def selected_tags(request):
    """The tags being filtered by (?tag=eva:40c3&tag=transport:1), without duplicates."""
    names = [name.strip().lower() for name in request.GET.getlist('tag') if name.strip()]
    return list(dict.fromkeys(names))


def filtered_crates(request):
    """The crates of the list with search and filters from the address, ordered by ID."""
    qs = (
        Crate.objects.select_related('location', 'crate_type')
        .prefetch_related('responsible', 'tags', 'photos')
        .annotate(item_count=Count('items', distinct=True))
        .order_by('code')
    )
    query = request.GET.get('q', '').strip()
    if query:
        qs = qs.filter(
            Q(name__icontains=query)
            | Q(code=normalize_code(query))
            | Q(description__icontains=query)
            | Q(attention_note__icontains=query)
            | Q(items__name__icontains=query)
            | Q(tags__scope__icontains=query)
            | Q(tags__value__icontains=query)
            | Q(responsible__username__icontains=query)
            | Q(responsible__first_name__icontains=query)
            | Q(responsible__last_name__icontains=query)
        ).distinct()
    if request.GET.getlist('c'):
        qs = qs.filter(code__in=picked_codes(request))
    if request.GET.get('mine'):
        qs = qs.filter(responsible=request.user)
    if request.GET.get('attention'):
        qs = qs.filter(needs_attention=True)
    # the crate has to carry every one of the chosen tags
    for name in selected_tags(request):
        tag = Tag.find(name)
        qs = qs.filter(tags=tag) if tag else qs.none()
    return qs


class CrateListView(LoginRequiredMixin, generic.ListView):
    """The list of crates, with search and filters in the address.

    The tag filter is kept with the account (preference "list-tags"): opening the
    list without one leads to the tags filtered by last, until they are taken
    out again or reset (?tag=).
    """

    model = Crate
    paginate_by = 50
    TAGS_KEY = 'list-tags'

    def get(self, request, *args, **kwargs):
        member = request.user
        remembered = member.preferences.get(self.TAGS_KEY) or []
        # The search form always sends q, so with q or tag in the address the filter was chosen just now.
        if 'tag' in request.GET or 'q' in request.GET:
            chosen = [name for name in selected_tags(request) if Tag.find(name)]
            if chosen != remembered:
                member.preferences = {**member.preferences, self.TAGS_KEY: chosen}
                member.save(update_fields=['preferences'])
        # A list narrowed to certain crates (?c=…) shows exactly those.
        elif remembered and not request.GET.getlist('c'):
            existing = [name for name in remembered if Tag.find(name)]
            if existing:
                params = request.GET.copy()
                params.setlist('tag', existing)
                return redirect(f'{request.path}?{params.urlencode()}')
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        return filtered_crates(self.request)

    def get_paginate_by(self, queryset):
        # chosen in the pager: the address wins, then what the member picked last
        sizes = get_user_model().PREFERENCES['per-page']
        for wish in (self.request.GET.get('per_page'), self.request.user.preferences.get('per-page')):
            if wish in sizes:
                return int(wish)
        return self.paginate_by

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['query'] = self.request.GET.get('q', '').strip()
        context['mine'] = bool(self.request.GET.get('mine'))
        context['attention'] = bool(self.request.GET.get('attention'))
        context['tags'] = Tag.objects.all()
        context['selected_tags'] = selected_tags(self.request)
        # crates the list is narrowed to come checked, ready for printing their labels
        context['picked'] = picked_codes(self.request)
        # for "previous" and "next": all filters except the page
        params = self.request.GET.copy()
        params.pop('page', None)
        context['filter_query'] = params.urlencode()
        # the same without the tags, and saying so: ?tag= forgets the remembered ones
        params.setlist('tag', [''])
        context['tag_reset_query'] = params.urlencode()
        # jump targets of the pager: two pages either side of the current one;
        # the outer ones are flagged, the phone leaves them out
        page = context['page_obj']
        sizes = [int(size) for size in get_user_model().PREFERENCES['per-page']]
        context['page_sizes'] = sizes
        context['page_size'] = context['paginator'].per_page
        # without pages the pager still offers the size, unless even the smallest holds everything
        context['show_pager'] = context['is_paginated'] or context['paginator'].count > sizes[0]
        if page:
            near = range(max(1, page.number - 2), min(page.paginator.num_pages, page.number + 2) + 1)
            context['page_window'] = [(number, abs(number - page.number) > 1) for number in near]
        context['copies'] = settings.PRINT_COPIES
        context['max_copies'] = MAX_COPIES
        context['print_variants'] = [(key, label) for key, (label, _, _) in PrintDispatchView.variants.items()]
        return context


class CrateDetailView(LoginRequiredMixin, CrateLookupMixin, generic.DetailView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['item_form'] = ItemForm()
        context['public_url'] = public_url(self.object, self.request)
        context['base_url_configured'] = bool(settings.PUBLIC_BASE_URL)
        context['copies'] = settings.PRINT_COPIES
        # neighbours in ID order: for paging through, on the phone by swiping
        neighbours = Crate.objects.only('code', 'name')
        context['previous_crate'] = neighbours.filter(code__lt=self.object.code).order_by('-code').first()
        context['next_crate'] = neighbours.filter(code__gt=self.object.code).order_by('code').first()
        return context


MAX_COPIES = 10


def copies_from(request):
    """How often each label or card is printed: ?copies=1…10, otherwise PRINT_COPIES."""
    try:
        copies = int(request.GET.get('copies', ''))
    except ValueError:
        copies = settings.PRINT_COPIES
    return min(max(copies, 1), MAX_COPIES)


class CardSheetMixin:
    """Print cards with all details and photos for the colour laser printer.

    A5 landscape: two cards on one A4 sheet in portrait.
    A6 landscape: four cards on one A4 sheet in landscape.
    A6 for low boxes: as A6, but the cards of a crate that is only 170 mm high are
    2 cm shorter, to fit on every side of the box. Higher crates in the same
    selection keep full cards.
    """

    template_name = 'crates/crate_card.html'
    # format -> (label, layout of the sheet)
    formats = {
        'a5': ('DIN A5', 'a5'),
        'a6': ('DIN A6', 'a6'),
        'a6-170': ('DIN A6 für 170-mm-Kisten', 'a6'),
    }
    cards_per_sheet = {'a5': 2, 'a6': 4}
    max_photos = 4

    def card_context(self, crates):
        chosen = self.request.GET.get('format')
        chosen = chosen if chosen in self.formats else 'a5'
        layout = self.formats[chosen][1]
        per_sheet = self.cards_per_sheet[layout]
        copies = copies_from(self.request)
        # Copies of a crate follow one another, so with A5 they are on the same sheet.
        cards = [
            {
                'crate': crate,
                'photos': list(crate.photos.all()[:self.max_photos]),
                'public_url': public_url(crate, self.request),
                'short': chosen == 'a6-170' and crate.crate_type.is_low,
            }
            for crate in crates
            for _ in range(copies)
        ]
        query = self.request.GET.copy()
        query.pop('format', None)
        query['copies'] = copies
        base = query.copy()
        base.pop('copies', None)
        return {
            'crate_count': len(crates),
            'copies': copies,
            'copy_choices': sorted({1, 2, 3, 4, copies}),
            # selection without the number of copies, for the copies switches
            'selection_base': base.urlencode(),
            'format': chosen,
            'layout': layout,
            'short_count': sum(card['short'] for card in cards),
            'formats': [(key, label) for key, (label, _) in self.formats.items()],
            'per_sheet': per_sheet,
            'sheets': [cards[start:start + per_sheet] for start in range(0, len(cards), per_sheet)],
            'cards': cards,
            # selection including the number of copies but without the format, for the format switches
            'selection': query.urlencode(),
        }


class CrateCardView(LoginRequiredMixin, CrateLookupMixin, CardSheetMixin, generic.DetailView):
    """The card of a single crate."""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.card_context([self.object]))
        context['back_url'] = self.object.get_absolute_url()
        return context


class CardSheetView(LoginRequiredMixin, CardSheetMixin, generic.TemplateView):
    """Cards of several crates together on as few sheets as possible: /cards/?c=0001&c=0002"""

    def get(self, request, *args, **kwargs):
        self.crates = selected_crates(request)
        if not self.crates:
            messages.error(request, 'Bitte mindestens eine Crate auswählen.')
            return redirect('crates:list')
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.card_context(self.crates))
        context['back_url'] = reverse('crates:list')
        return context


class CrateLabelView(LoginRequiredMixin, CrateLookupMixin, generic.View):
    """The label as PNG or PDF in print resolution; printing is done from any device."""

    def get_queryset(self):
        return Crate.objects.all()

    def get(self, request, *args, **kwargs):
        crate = self.get_object()
        url = public_url(crate, request)
        # ?font=… shows the label in another font for comparison.
        font = request.GET.get('font')
        if font not in FONTS:
            font = None
        if kwargs['extension'] == 'pdf':
            pages = [(url, crate.code)] * copies_from(request)
            response = HttpResponse(labels_pdf(pages, font=font), content_type='application/pdf')
        else:
            # ?nfc=0 leaves out the NFC logo: the print cards carry no tag.
            nfc = False if request.GET.get('nfc') == '0' else None
            response = HttpResponse(label_png(url, crate.code, font=font, nfc=nfc), content_type='image/png')
        disposition = 'attachment' if request.GET.get('download') else 'inline'
        response['Content-Disposition'] = f'{disposition}; filename="crate-{crate.code}.{kwargs["extension"]}"'
        return response


def selected_crates(request, data=None):
    """The crates checked in the list (?c=0001&c=0002), ordered by ID."""
    data = request.GET if data is None else data
    codes = {normalize_code(code) for code in data.getlist('c') if len(code) <= 4}
    return list(Crate.objects.filter(code__in=codes).order_by('code'))


class BulkTagView(LoginRequiredMixin, generic.View):
    """Adds or removes tags on all crates checked in the list.

    POST /tag/ with c=0001&c=0002, tags=transport:1 and action=add|remove
    """

    def post(self, request, *args, **kwargs):
        target = request.POST.get('next', '')
        if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            target = reverse('crates:list')
        crates = selected_crates(request, request.POST)
        names = request.POST.get('tags', '').replace(',', ' ').split()
        if not crates or not names:
            messages.error(request, 'Bitte Crates auswählen und ein Tag wählen.')
            return redirect(target)
        # only tags from the fixed selection; managers create new ones under "Tags verwalten"
        tags = [Tag.find(name) for name in names]
        if None in tags:
            unknown = ', '.join(name for name, tag in zip(names, tags) if tag is None)
            messages.error(request, f'Dieses Tag gibt es nicht: {unknown}.')
            return redirect(target)
        tags = list(dict.fromkeys(tags))
        shown = ', '.join(str(tag) for tag in tags)
        count = f'{len(crates)} Crate{"s" if len(crates) != 1 else ""}'
        adding = request.POST.get('action') != 'remove'
        if adding and Tag.clashing(tags):
            messages.error(request, f'Pro Bereich geht nur ein Tag: {shown}.')
            return redirect(target)
        if request.POST.get('action') == 'remove':
            with recording(request.user, f'Tags entfernt: {shown}', *crates):
                for crate in crates:
                    crate.tags.remove(*tags)
            messages.success(request, f'{shown} von {count} entfernt.')
        else:
            # one tag per scope: what a crate carried in these scopes goes
            replaced = []
            with recording(request.user, f'Tags gesetzt: {shown}', *crates):
                for crate in crates:
                    replaced += [tag for tag in crate.add_tags(*tags)[1] if tag not in replaced]
            gone = f' Ersetzt: {", ".join(sorted(str(tag) for tag in replaced))}.' if replaced else ''
            messages.success(request, f'{shown} an {count} gesetzt.{gone}')
        return redirect(target)


def _csv_cell(value):
    """As text for a spreadsheet: anything that starts like a formula is defused."""
    text = str(value)
    return f"'{text}" if text[:1] in ('=', '+', '-', '@') else text


class PackListView(LoginRequiredMixin, generic.View):
    """Packing list for ticking off: printable or as CSV.

    /packlist/?tag=eva:40c3            all crates matching the filters of the list
    /packlist/?c=0001&c=0002           the crates checked in the list
    format=csv                         a CSV file instead of the page
    format=md                          a Markdown file with a checklist instead of the page
    """

    def get(self, request, *args, **kwargs):
        tags = selected_tags(request)
        if request.GET.getlist('c'):
            crates = Crate.objects.filter(pk__in=[crate.pk for crate in selected_crates(request)])
            crates = crates.select_related('location', 'crate_type').prefetch_related('responsible', 'tags')
            crates = list(crates.annotate(item_count=Count('items', distinct=True)).order_by('code'))
            tags = []
        else:
            crates = list(filtered_crates(request))
        title = f'Packliste {" ".join(tags)}' if tags else 'Packliste'
        if request.GET.get('format') == 'csv':
            return self.csv(request, crates, tags)
        if request.GET.get('format') == 'md':
            return self.markdown(request, crates, tags, title)
        params, markdown_params = request.GET.copy(), request.GET.copy()
        params['format'] = 'csv'
        markdown_params['format'] = 'md'
        # back to the list with the same filters; checked crates are not part of the address there
        back = request.GET.copy()
        for key in ('c', 'format', 'copies'):
            back.pop(key, None)
        context = {
            'crates': crates, 'title': title,
            'csv_url': f'?{params.urlencode()}',
            'markdown_url': f'?{markdown_params.urlencode()}',
            'back_url': f"{reverse('crates:list')}{'?' + back.urlencode() if back else ''}",
        }
        return render(request, 'crates/packlist.html', context)

    @staticmethod
    def filename(tags, extension):
        name = re.sub(r'[^A-Za-z0-9._-]+', '-', '-'.join(tags)).strip('-') or 'liste'
        return f'crates-{name}.{extension}'

    def markdown(self, request, crates, tags, title):
        """The packing list as a Markdown checklist for ticking off, e.g. for wiki, pad or issue.

        A list rather than a table: Markdown only has checkboxes (`- [ ]`) on list items.
        """

        def text(value):
            # single-line, and characters with a meaning in Markdown stay what they are
            return re.sub(r'([\\`*_\[\]<>|])', r'\\\1', ' '.join(str(value).split()))

        lines = [
            f'# {text(title)}', '',
            f'{len(crates)} Crate{"s" if len(crates) != 1 else ""} · Stand {date_format(timezone.localdate(), "SHORT_DATE_FORMAT")}', '',
        ]
        for crate in crates:
            details = [text(crate.crate_type)]
            details.append(text(', '.join(str(member) for member in crate.responsible.all())))
            if crate.location:
                details.append(text(crate.location))
            details += [f'`{tag}`' for tag in crate.tags.all()]
            lines.append(f'- [ ] **[{crate.code}]({public_url(crate, request)})** {text(crate.name)} – {" · ".join(details)}')
            if crate.needs_attention:
                note = f': {text(crate.attention_note)}' if crate.attention_note else ''
                lines.append(f'  - ⚠ Needs attention{note}')
        response = HttpResponse('\n'.join(lines) + '\n', content_type='text/markdown; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{self.filename(tags, "md")}"'
        return response

    def csv(self, request, crates, tags):
        # semicolon and BOM so that a German Excel opens the file correctly without asking
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{self.filename(tags, "csv")}"'
        response.write('\ufeff')
        writer = csv.writer(response, delimiter=';')
        writer.writerow([
            'ID', 'Bezeichnung', 'Typ', 'Verantwortliche', 'Lagerort', 'Tags',
            'Needs attention', 'Bemerkung', 'Positionen', 'Adresse',
        ])
        for crate in crates:
            writer.writerow([_csv_cell(value) for value in (
                crate.code, crate.name, crate.crate_type,
                ', '.join(str(member) for member in crate.responsible.all()), crate.location or '',
                ' '.join(str(tag) for tag in crate.tags.all()),
                'ja' if crate.needs_attention else '', crate.attention_note, crate.item_count,
                public_url(crate, request),
            )])
        return response


class PrintDispatchView(LoginRequiredMixin, generic.View):
    """Target of the print bar in the list: redirects depending on the chosen variant.

    /print/?what=labels-pdf&copies=2&c=0001&c=0002
    """

    # variant -> (label in the selection, view, format)
    variants = {
        'labels-pdf': ('Labels als PDF', 'crates:labels', 'pdf'),
        'labels-ql': ('Labels als QL-Druckdatei (mit Schnitt)', 'crates:labels', 'ql'),
        'cards-a5': ('Karten DIN A5 (2 pro Blatt)', 'crates:cards', 'a5'),
        'cards-a6': ('Karten DIN A6 (4 pro Blatt)', 'crates:cards', 'a6'),
        'cards-a6-170': ('Karten DIN A6 für 170-mm-Kisten (2 cm niedriger)', 'crates:cards', 'a6-170'),
        'packlist': ('Packliste zum Ausdrucken', 'crates:packlist', 'html'),
        'packlist-csv': ('Packliste als CSV', 'crates:packlist', 'csv'),
        'packlist-md': ('Packliste als Markdown', 'crates:packlist', 'md'),
    }

    def get(self, request, *args, **kwargs):
        _, view, variant_format = self.variants.get(request.GET.get('what'), self.variants['labels-pdf'])
        query = request.GET.copy()
        query.pop('what', None)
        query['format'] = variant_format
        return redirect(f'{reverse(view)}?{query.urlencode()}')


class LabelSheetView(LoginRequiredMixin, generic.View):
    """Labels of several crates in one print file for the QL-700: /labels/?c=0001&c=0002

    format=pdf  one page per label; the printer driver cuts after every page
    format=ql   Brother raster data with a cut command after every label, raw to the printer
    """

    def get(self, request, *args, **kwargs):
        crates = selected_crates(request)
        if not crates:
            messages.error(request, 'Bitte mindestens eine Crate auswählen.')
            return redirect('crates:list')
        copies = copies_from(request)
        labels = [(public_url(crate, request), crate.code) for crate in crates for _ in range(copies)]
        name = f'crate-{crates[0].code}' if len(crates) == 1 else f'crates-{crates[0].code}-{crates[-1].code}'
        if request.GET.get('format') == 'ql':
            try:
                data = labels_ql_raster(labels)
            except ValueError as error:
                messages.error(request, str(error))
                return redirect('crates:list')
            response = HttpResponse(data, content_type='application/octet-stream')
            response['Content-Disposition'] = f'attachment; filename="{name}-ql700.bin"'
        else:
            response = HttpResponse(labels_pdf(labels), content_type='application/pdf')
            response['Content-Disposition'] = f'inline; filename="{name}-labels.pdf"'
        return response


class ExtraLabelsView(LoginRequiredMixin, generic.TemplateView):
    """Labels that belong to no crate, e.g. "property of c-base e.V.": /labels/extra/

    Each kind (EXTRA_LABELS in labels.py) is offered with a preview and a number field.
    """

    template_name = 'crates/extra_labels.html'
    max_count = 100

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['kinds'] = [
            {'key': key, **spec, 'text': extra_label_text(key, self.request)} for key, spec in EXTRA_LABELS.items()
        ]
        context['max_count'] = self.max_count
        context['max_length'] = (TEXT_MAX_LENGTH + 1) * TEXT_MAX_LINES
        context['max_lines'] = TEXT_MAX_LINES
        return context


def extra_label_text(kind, request):
    """What an extra label says: its lines, the address of the member, or the text from ?text=…"""
    spec = EXTRA_LABELS[kind]
    source = spec.get('source')
    if source == 'email':
        # always the c-base address, also when the account carries another one
        return f'{request.user.username}@{settings.MEMBER_EMAIL_DOMAIN}'
    if source == 'text':
        return clean_text(request.GET.get('text', ''))
    return ' '.join(spec['lines'])


class ExtraLabelView(LoginRequiredMixin, generic.View):
    """One kind of extra label: the preview as PNG, or ?count=20 of them as a QL print file with cuts.

    The kind "custom" takes its text from ?text=…, one line of the label per line.
    """

    def get(self, request, *args, **kwargs):
        kind = kwargs['kind']
        if kind not in EXTRA_LABELS:
            raise Http404('Diese Art Label gibt es nicht.')
        text = extra_label_text(kind, request)
        if kwargs['extension'] == 'png':
            # nothing typed yet, or only characters the font has no ink for: an empty strip
            try:
                image = extra_label_png(kind, text=text)
            except ValueError:
                image = blank_label_png()
            return HttpResponse(image, content_type='image/png')
        try:
            count = int(request.GET.get('count', ''))
        except ValueError:
            count = 1
        count = min(max(count, 1), ExtraLabelsView.max_count)
        try:
            data = ql_raster([extra_label(kind, text=text)] * count)
        except ValueError as error:
            messages.error(request, str(error))
            return redirect('crates:extra-labels')
        response = HttpResponse(data, content_type='application/octet-stream')
        response['Content-Disposition'] = f'attachment; filename="{kind}-{count}x-ql700.bin"'
        return response


class SignsView(LoginRequiredMixin, generic.TemplateView):
    """Signs in the design of the 40C3, set and printed in the browser: /signs/?h=Gaffer-Bar&t=…

    The parameters describe the sign (signs.py); the page keeps them in its address.
    """

    template_name = 'crates/signs.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(sign_context(self.request.GET))
        return context


class SignQrView(LoginRequiredMixin, generic.View):
    """The QR code of a sign as an SVG: /signs/qr.svg?c=https://c-base.org"""

    def get(self, request, *args, **kwargs):
        try:
            image = qr_svg(qr_content(request.GET.get('c', '')))
        except ValueError as error:
            return HttpResponseBadRequest(str(error), content_type='text/plain; charset=utf-8')
        return HttpResponse(image, content_type='image/svg+xml')


class MemberSearchView(LoginRequiredMixin, generic.View):
    """Suggestions for the search field of the responsible members: /members/search/?q=ali"""

    limit = 10

    def get(self, request, *args, **kwargs):
        members = Member.objects.exclude(username=Member.UNKNOWN_USERNAME)
        terms = request.GET.get('q', '').split()
        # every word has to occur, whether in the username, first name or last name
        for term in terms:
            members = members.filter(
                Q(username__icontains=term) | Q(first_name__icontains=term) | Q(last_name__icontains=term)
            )
        found = members.order_by('username')[:self.limit] if terms else []
        return JsonResponse({'results': [member_choice(member) for member in found]})


def member_choice(member):
    """A member as the search field of the responsible members expects it."""
    return {'id': member.pk, 'label': member.label, 'username': member.username}


class ManagerRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Only for the "Manager" role; all other logged-in users get 403."""

    def test_func(self):
        return self.request.user.is_manager


class MemberAddView(ManagerRequiredMixin, generic.View):
    """Reserves a member who has never logged in: POST /members/add/ with username=…"""

    def post(self, request, *args, **kwargs):
        try:
            member = Member.reserve(request.POST.get('username', ''))
        except ValueError as error:
            return JsonResponse({'error': str(error)}, status=400)
        return JsonResponse(member_choice(member))


class TagManageView(ManagerRequiredMixin, generic.TemplateView):
    """Managers create, rename and delete tags: /tags/"""

    template_name = 'crates/tag_manage.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['tags'] = Tag.objects.annotate(crate_count=Count('crates'))
        return context

    def post(self, request, *args, **kwargs):
        action = request.POST.get('action')
        try:
            if action == 'add':
                names = Tag.parse_many(request.POST.get('names', ''))
                if not names:
                    raise ValueError('Bitte ein Tag angeben.')
                created = [
                    f'{scope}:{value}' for scope, value in names
                    if Tag.objects.get_or_create(scope=scope, value=value)[1]
                ]
                if created:
                    messages.success(request, f'Angelegt: {", ".join(created)}.')
                else:
                    messages.info(request, 'Diese Tags gab es schon.')
            else:
                tag = get_object_or_404(Tag, pk=request.POST.get('tag'))
                old = str(tag)
                if action == 'delete':
                    tag.delete()
                    messages.success(request, f'{old} gelöscht.')
                elif action == 'rename':
                    scope, value = Tag.parse(request.POST.get('name', ''))
                    if Tag.objects.filter(scope=scope, value=value).exclude(pk=tag.pk).exists():
                        raise ValueError(f'{scope}:{value} gibt es schon.')
                    tag.scope, tag.value = scope, value
                    tag.save()
                    if str(tag) != old:
                        messages.success(request, f'{old} heißt jetzt {tag}.')
        except ValueError as error:
            messages.error(request, str(error))
            if action == 'add':
                # the input stays so that it can be corrected
                return self.render_to_response(self.get_context_data(entered=request.POST.get('names', '')))
        return redirect('crates:tags')


class LocationManageView(ManagerRequiredMixin, generic.TemplateView):
    """Managers create, change and delete storage locations: /locations/"""

    template_name = 'crates/location_manage.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['locations'] = Location.objects.annotate(crate_count=Count('crates'))
        return context

    def post(self, request, *args, **kwargs):
        action = request.POST.get('action')
        name = ' '.join(request.POST.get('name', '').split())
        description = request.POST.get('description', '').strip()
        location = None if action == 'add' else get_object_or_404(Location, pk=request.POST.get('location'))
        if action == 'delete':
            old = location.name
            location.delete()
            messages.success(request, f'{old} gelöscht.')
            return redirect('crates:locations')
        try:
            if not name:
                raise ValueError('Bitte einen Namen angeben.')
            if len(name) > Location._meta.get_field('name').max_length:
                raise ValueError('Der Name ist zu lang (höchstens 100 Zeichen).')
            same = Location.objects.filter(name__iexact=name)
            if location is not None:
                same = same.exclude(pk=location.pk)
            if same.exists():
                raise ValueError(f'{same.first().name} gibt es schon.')
        except ValueError as error:
            messages.error(request, str(error))
            if action == 'add':
                # the input stays so that it can be corrected
                return self.render_to_response(self.get_context_data(entered={'name': name, 'description': description}))
            return redirect('crates:locations')
        if action == 'add':
            Location.objects.create(name=name, description=description)
            messages.success(request, f'Angelegt: {name}.')
        elif (location.name, location.description) != (name, description):
            old = location.name
            location.name, location.description = name, description
            location.save()
            messages.success(request, f'{old} heißt jetzt {name}.' if old != name else f'{name} gespeichert.')
        return redirect('crates:locations')


class RemindView(ManagerRequiredMixin, generic.TemplateView):
    """Preview and sending of the reminders to the responsible members: /remind/"""

    template_name = 'crates/remind.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['plan'] = make_plan()
        context['mail_enabled'] = settings.MAIL_ENABLED
        context['interval_days'] = settings.REMINDER_INTERVAL_DAYS
        return context

    def post(self, request, *args, **kwargs):
        target = f"{reverse('crates:list')}?attention=1"
        if not settings.MAIL_ENABLED:
            messages.error(request, 'Der Mailversand ist nicht eingerichtet (EMAIL_HOST fehlt).')
            return redirect('crates:remind')
        # The plan is rebuilt on submit: whoever has been reminded in the meantime gets no second mail.
        sent, failed = send_reminders(make_plan(), request.user, request)
        if sent:
            crates = len({crate.pk for reminder in sent for crate in reminder.crates})
            messages.success(request, f'{len(sent)} Mail{"s" if len(sent) != 1 else ""} verschickt, zu {crates} Crate{"s" if crates != 1 else ""}.')
        if failed:
            names = ', '.join(str(reminder.member) for reminder in failed)
            messages.error(request, f'Nicht verschickt werden konnte die Mail an: {names}.')
        if not sent and not failed:
            messages.info(request, 'Es gab niemanden zu erinnern.')
        return redirect(target)


class CrateFormMixin:
    form_class = CrateForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'user': self.request.user}


class SourceCrateMixin:
    """?from=<ID> names an existing crate whose details the form starts with."""

    @cached_property
    def source(self):
        """The crate named by ?from=, or None."""
        value = self.request.GET.get('from')
        if value is None:
            return None
        if not re.fullmatch(r'[0-9A-Fa-f]{1,4}', value) or normalize_code(value) == DEV_NULL_CODE:
            raise Http404('Diese Crate lässt sich nicht clonen.')
        return get_object_or_404(Crate, code=normalize_code(value))


class CrateCreateView(ManagerRequiredMixin, SourceCrateMixin, CrateFormMixin, generic.CreateView):
    """For now only managers create new crates; every member may still edit.

    /new/?template=<number> starts with what a template says, /new/?from=<ID>
    with the details of an existing crate: a clone. Both bring, on request, a
    copy of their items; photos and the attention flag describe the one box and
    stay with it.

    "Anzahl" creates the same crate several times, each with its own ID. The
    list then shows exactly these, checked for printing their labels.
    """

    model = Crate

    @cached_property
    def template(self):
        """The template the form starts with, or None. Cloning takes precedence."""
        value = self.request.GET.get('template')
        if value is None or self.source is not None:
            return None
        if not value.isdecimal():
            raise Http404('Diese Vorlage gibt es nicht.')
        return get_object_or_404(CrateTemplate, pk=value)

    def get_initial(self):
        start = self.source or self.template
        if start is None:
            return {'responsible': [self.request.user.pk]}
        return {
            'name': start.name, 'description': start.description, 'crate_type': start.crate_type_id,
            'location': start.location_id,
            'responsible': list(start.responsible.values_list('pk', flat=True)),
            'tags': list(start.tags.values_list('pk', flat=True)),
        }

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'source': self.source or self.template, 'batch': True}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(source=self.source, template=self.template, **kwargs)
        if self.source is None:
            context['crate_templates'] = CrateTemplate.objects.all()
        return context

    def form_valid(self, form):
        source, template, comment = self.source, self.template, 'Crate angelegt'
        if source is not None:
            comment = f'Crate angelegt als Kopie von {source.code}'
        elif template is not None:
            comment = f'Crate angelegt aus Vorlage „{template.label}“'
        start = source or template
        items = list(start.items.all()) if start is not None and form.cleaned_data.get('copy_items') else []
        # all of them or none: half a stack would leave IDs behind that nobody expects
        with transaction.atomic():
            self.object = form.save()
            crates = [self.object]
            for _ in range((form.cleaned_data.get('count') or 1) - 1):
                crate = Crate.objects.create(**{
                    field: getattr(self.object, field)
                    for field in ('name', 'description', 'crate_type', 'location', 'needs_attention', 'attention_note')
                })
                crate.responsible.set(form.cleaned_data['responsible'])
                crate.tags.set(form.cleaned_data['tags'])
                crates.append(crate)
            Item.objects.bulk_create(
                Item(crate=crate, name=item.name, quantity=item.quantity, note=item.note)
                for crate in crates for item in items
            )
        snapshot(self.request.user, comment, *crates)
        if len(crates) == 1:
            return redirect(self.object)
        messages.success(self.request, f'{len(crates)} Crates angelegt: {crates[0].code} bis {crates[-1].code}.')
        return redirect(f"{reverse('crates:list')}?{'&'.join(f'c={crate.code}' for crate in crates)}")


class TemplateListView(ManagerRequiredMixin, generic.ListView):
    """Managers keep the templates for new crates: /templates/"""

    template_name = 'crates/template_list.html'

    def get_queryset(self):
        return CrateTemplate.objects.select_related('crate_type', 'location').prefetch_related('responsible', 'tags', 'items')


class TemplateFormMixin(ManagerRequiredMixin):
    model = CrateTemplate
    form_class = CrateTemplateForm
    template_name = 'crates/template_form.html'
    success_url = reverse_lazy('crates:templates')

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'user': self.request.user}


class TemplateCreateView(SourceCrateMixin, TemplateFormMixin, generic.CreateView):
    """/templates/new/?from=<ID> starts with an existing crate: "Als Vorlage speichern"."""

    def get_initial(self):
        source = self.source
        if source is None:
            # like the form itself: nobody chosen means "unbecannt"
            return {'responsible': [Member.unknown().pk]}
        return {
            'label': source.name, 'name': source.name, 'description': source.description,
            'crate_type': source.crate_type_id, 'location': source.location_id,
            'responsible': list(source.responsible.values_list('pk', flat=True)),
            'tags': list(source.tags.values_list('pk', flat=True)),
        }

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if self.source is not None:
            kwargs['items'] = self.source.items.all()
        return kwargs

    def get_context_data(self, **kwargs):
        return super().get_context_data(source=self.source, **kwargs)

    def form_valid(self, form):
        messages.success(self.request, f'Vorlage „{form.instance.label}“ angelegt.')
        return super().form_valid(form)


class TemplateUpdateView(TemplateFormMixin, generic.UpdateView):
    pass


class TemplateDeleteView(ManagerRequiredMixin, generic.DeleteView):
    model = CrateTemplate
    http_method_names = ['post']
    success_url = reverse_lazy('crates:templates')

    def form_valid(self, form):
        messages.success(self.request, f'Vorlage „{self.object.label}“ gelöscht.')
        return super().form_valid(form)


class CrateUpdateView(LoginRequiredMixin, CrateLookupMixin, CrateFormMixin, generic.UpdateView):
    def form_valid(self, form):
        if not form.has_changed():
            return redirect(self.object)
        with recording(self.request.user, 'Angaben bearbeitet', self.object):
            return super().form_valid(form)


class CrateDeleteView(ManagerRequiredMixin, CrateLookupMixin, generic.DeleteView):
    """Only managers delete crates; all other logged-in users get 403."""

    success_url = reverse_lazy('crates:list')

    def dispatch(self, request, *args, **kwargs):
        # /dev/null stays: neither the question nor the deletion is offered for it
        is_manager = request.user.is_authenticated and request.user.is_manager
        if is_manager and normalize_code(kwargs['code']) == DEV_NULL_CODE:
            crate = self.get_object()
            messages.error(request, f'{DEV_NULL_CODE} ist /dev/null und lässt sich nicht löschen.')
            return redirect(crate)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        # the last state stays in the history; the admin can recover the crate from it
        snapshot(self.request.user, 'Crate gelöscht', self.object)
        return super().form_valid(form)


class CrateMoveView(LoginRequiredMixin, CrateLookupMixin, generic.DetailView):
    """Moves the contents of a crate into another one: /<ID>/move/?to=<ID>

    The two crates swap their contents, so nothing is lost. GET shows both side
    by side – what moves, and what comes back from the target. Only the POST
    from that preview moves anything.
    """

    template_name = 'crates/crate_move.html'

    def find_target(self, value):
        """The target crate for the entered ID and, if it cannot be used, the reason why."""
        value = value.strip()
        if not value:
            return None, ''
        if not re.fullmatch(r'[0-9A-Fa-f]{1,4}', value):
            return None, f'„{value}“ ist keine Crate-ID.'
        code = normalize_code(value)
        if code == self.object.code:
            return None, 'Das ist dieselbe Crate.'
        if code == DEV_NULL_CODE:
            return None, f'{DEV_NULL_CODE} ist /dev/null – dorthin zieht nichts um.'
        target = Crate.objects.filter(code=code).first()
        return target, '' if target else f'Die Crate {code} gibt es nicht.'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        entered = self.request.POST.get('to') or self.request.GET.get('to', '')
        context['entered'] = entered.strip()
        context['movable'] = self.object.code != DEV_NULL_CODE
        target, context['target_error'] = self.find_target(entered)
        context['target'] = target
        if target:
            context['moving'], context['returning'] = Contents.of(self.object), Contents.of(target)
        context['choices'] = Crate.objects.exclude(code__in=[self.object.code, DEV_NULL_CODE]).only('code', 'name')
        return context

    def post(self, request, *args, **kwargs):
        crate = self.object = self.get_object()
        target, _ = self.find_target(request.POST.get('to', ''))
        if target is None or crate.code == DEV_NULL_CODE:
            return self.render_to_response(self.get_context_data())
        try:
            with recording(request.user, f'Inhalt getauscht: {crate.code} ⇄ {target.code}', crate, target):
                crate.swap_contents_with(target)
        except ValueError as error:
            messages.error(request, str(error))
            return self.render_to_response(self.get_context_data())
        messages.success(
            request,
            f'Der Inhalt von {crate.code} ist nach {target.code} umgezogen; was dort stand, ist jetzt in {crate.code}.',
        )
        return redirect(target)


class CrateEmptyView(LoginRequiredMixin, CrateLookupMixin, generic.View):
    """Empties a crate: items, photos and tags go, status:empty is set (see Crate.empty)."""

    def post(self, request, *args, **kwargs):
        crate = get_object_or_404(Crate, code=normalize_code(kwargs['code']))
        try:
            with recording(request.user, 'Geleert: Inhalt, Fotos und Tags entfernt, status:empty gesetzt', crate) as change:
                if not crate.empty():
                    change.nothing()
        except ValueError as error:
            messages.error(request, str(error))
            return redirect(crate)
        if change.happened:
            messages.success(request, f'{crate.code} ist geleert. Der Stand davor steht im Verlauf.')
        else:
            messages.info(request, f'{crate.code} war schon leer.')
        return redirect(crate)


class CrateHistoryView(LoginRequiredMixin, CrateLookupMixin, generic.DetailView):
    """Who changed the crate when: /<ID>/history/"""

    template_name = 'crates/crate_history.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['revisions'] = revisions_of(self.object)
        return context


class RevisionLookupMixin(CrateLookupMixin):
    """Finds the crate and one of its recorded states; a revision of another crate is 404."""

    def get_recorded(self):
        crate = self.get_object()
        revision = get_object_or_404(revisions_of(crate), pk=self.kwargs['revision'])
        contents = Contents.from_revision(crate, revision)
        if contents is None:
            raise Http404('Dieser Stand gehört nicht zu der Crate.')
        return crate, contents


class CrateRevisionView(LoginRequiredMixin, RevisionLookupMixin, generic.DetailView):
    """An older state next to the present one, and the button that restores it: /<ID>/history/<revision>/"""

    template_name = 'crates/crate_revision.html'

    def get(self, request, *args, **kwargs):
        self.object, recorded = self.get_recorded()
        latest = revisions_of(self.object).first()
        return self.render_to_response(self.get_context_data(
            revision=recorded.revision, recorded=recorded, current=Contents.of(self.object),
            is_latest=latest.pk == recorded.revision.pk,
        ))

    def post(self, request, *args, **kwargs):
        crate, recorded = self.get_recorded()
        restore(crate, recorded, request.user)
        when = date_format(timezone.localtime(recorded.revision.date_created), 'SHORT_DATETIME_FORMAT')
        messages.success(request, f'{crate.code} ist wieder auf dem Stand vom {when}. Der Stand davor steht im Verlauf.')
        return redirect(crate)


class RevisionPhotoView(LoginRequiredMixin, RevisionLookupMixin, generic.View):
    """Serves a photo as a recorded state shows it – even if it has been deleted from the crate since."""

    def get_queryset(self):
        return Crate.objects.all()

    def get(self, request, *args, **kwargs):
        crate, recorded = self.get_recorded()
        address = request.path
        photo = next((photo for photo in recorded.photos if address in (photo.url, photo.thumbnail_url)), None)
        if photo is None:
            raise Http404('Dieses Foto gehört nicht zu dem Stand.')
        name = photo.thumbnail if kwargs['variant'] == 'thumbnail' else photo.image
        try:
            response = FileResponse(Photo._meta.get_field('image').storage.open(name, 'rb'), content_type='image/jpeg')
        except FileNotFoundError:
            raise Http404('Die Bilddatei fehlt.')
        response['Cache-Control'] = 'private, max-age=86400'
        return response


class ItemCreateView(LoginRequiredMixin, generic.CreateView):
    model = Item
    form_class = ItemForm

    def dispatch(self, request, *args, **kwargs):
        self.crate = get_object_or_404(Crate, code=normalize_code(kwargs['code']))
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        return redirect(self.crate)

    def form_valid(self, form):
        form.instance.crate = self.crate
        with recording(self.request.user, f'Position hinzugefügt: {form.instance}', self.crate):
            form.save()
        return redirect(self.crate)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['crate'] = self.crate
        return context


class ItemUpdateView(LoginRequiredMixin, generic.UpdateView):
    model = Item
    form_class = ItemForm

    def form_valid(self, form):
        if not form.has_changed():
            return redirect(self.get_success_url())
        with recording(self.request.user, f'Position geändert: {form.instance}', self.object.crate):
            return super().form_valid(form)

    def get_success_url(self):
        return self.object.crate.get_absolute_url()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['crate'] = self.object.crate
        return context


class ItemDeleteView(LoginRequiredMixin, generic.DeleteView):
    model = Item
    http_method_names = ['post']

    def form_valid(self, form):
        with recording(self.request.user, f'Position entfernt: {self.object}', self.object.crate):
            return super().form_valid(form)

    def get_success_url(self):
        return self.object.crate.get_absolute_url()


class PhotoUploadView(LoginRequiredMixin, generic.View):
    """Accepts one or more photos of the contents, straight from the phone camera or from the gallery."""

    def post(self, request, *args, **kwargs):
        crate = get_object_or_404(Crate, code=normalize_code(kwargs['code']))
        uploads = request.FILES.getlist('images')
        if not uploads:
            messages.error(request, 'Es wurde kein Bild ausgewählt.')
        added = 0
        with recording(request.user, 'Foto hinzugefügt', crate) as change:
            for upload in uploads:
                try:
                    Photo.create_from_upload(crate, upload, request.user)
                    added += 1
                except PhotoError as error:
                    messages.error(request, str(error))
            if not added:
                change.nothing()
        return redirect(f'{crate.get_absolute_url()}#fotos')


class PhotoLookupMixin:
    """Finds the photo by crate ID and photo number; if the two do not match, the result is 404."""

    def get_photo(self):
        return get_object_or_404(Photo, pk=self.kwargs['pk'], crate__code=normalize_code(self.kwargs['code']))


class PhotoFileView(LoginRequiredMixin, PhotoLookupMixin, generic.View):
    """Serves image, thumbnail or print card tile – like everything else only to logged-in members."""

    suffixes = {'image': '', 'thumbnail': '-thumb', 'card': '-card'}

    def get(self, request, *args, **kwargs):
        photo = self.get_photo()
        variant = kwargs['variant']
        field = photo.thumbnail if variant == 'thumbnail' else photo.image
        try:
            if variant == 'card':
                with field.open('rb') as source:
                    response = HttpResponse(card_tile(source), content_type='image/jpeg')
            else:
                response = FileResponse(field.open('rb'), content_type='image/jpeg')
        except FileNotFoundError:
            raise Http404('Die Bilddatei fehlt.')
        # Name when saving: crate ID and photo number, e.g. 10F0-7.jpg
        response['Content-Disposition'] = f'inline; filename="{photo.crate.code}-{photo.pk}{self.suffixes[variant]}.jpg"'
        # A photo never changes; at most it gets deleted.
        response['Cache-Control'] = 'private, max-age=86400'
        return response


class PhotoDeleteView(LoginRequiredMixin, PhotoLookupMixin, generic.DeleteView):
    model = Photo
    http_method_names = ['post']

    def get_object(self, queryset=None):
        return self.get_photo()

    def form_valid(self, form):
        with recording(self.request.user, 'Foto gelöscht', self.object.crate):
            return super().form_valid(form)

    def get_success_url(self):
        return f'{self.object.crate.get_absolute_url()}#fotos'
