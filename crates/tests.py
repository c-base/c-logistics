from datetime import timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail
from django.core.management import call_command
from django.db.models import ProtectedError
from django.utils import timezone
from unittest import mock
import csv
import io
import os
import qrcode
import re
import time
import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image, ImageOps
from django.urls import reverse

from reversion.models import Revision

from . import signs
from .history import revisions_of
from .labels import EXTRA_LABELS, FONTS, extra_label, labels_ql_raster, nfc_logo, public_url, ql_raster, render_label
from .models import Crate, CrateTemplate, CrateType, Item, Location, Photo, Tag, format_code


def box(height=320, color='grau'):
    """A Eurobox type of the given height and colour."""
    return CrateType.objects.get_or_create(name='EUROBOX', length_mm=600, width_mm=400, height_mm=height, color=color)[0]


# Independent of a local .env.
@override_settings(PUBLIC_BASE_URL='', LABEL_FONT='baijamjuree', LABEL_WIDTH_PX=696, PRINT_COPIES=1)
class CrateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member = get_user_model().objects.create_user('alice', password='pw')
        cls.other = get_user_model().objects.create_user('bob', password='pw')
        cls.crate = Crate.objects.create(name='Kabelkiste')
        cls.crate.responsible.add(cls.member)
        Item.objects.create(crate=cls.crate, name='HDMI-Kabel', quantity=4)
        cls.other_crate = Crate.objects.create(name='Werkzeug')
        cls.other_crate.responsible.add(cls.other)

    def setUp(self):
        self.client.force_login(self.member)

    def make_manager(self):
        self.member.groups.add(Group.objects.get(name='Manager'))

    def test_only_managers_create_crates(self):
        url = reverse('crates:create')
        # no link, no form, no creating
        self.assertNotContains(self.client.get(reverse('crates:list')), f'href="{url}"')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {'name': 'Heimlich', 'crate_type': box().pk}).status_code, 403)
        self.assertFalse(Crate.objects.filter(name='Heimlich').exists())
        # every member may still edit
        self.assertEqual(self.client.get(reverse('crates:update', args=[self.crate.code])).status_code, 200)
        self.make_manager()
        self.assertContains(self.client.get(reverse('crates:list')), f'href="{url}"', count=2)
        # the button in the list has the hotkey N
        self.assertContains(self.client.get(reverse('crates:list')), f'href="{url}" data-hotkey="n"', count=1)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_detail_links_to_the_neighbouring_crates(self):
        last = Crate.objects.create(name='Letzte')
        first, middle = self.client.get(self.crate.get_absolute_url()), self.client.get(self.other_crate.get_absolute_url())
        # before 0001 there is only 0000, created by a migration, and nothing before that
        self.assertContains(first, 'rel="prev" href="/0000"')
        self.assertNotContains(self.client.get('/0000'), 'rel="prev"')
        self.assertContains(first, f'rel="next" href="{self.other_crate.get_absolute_url()}"')
        self.assertContains(middle, f'rel="prev" href="{self.crate.get_absolute_url()}"')
        self.assertContains(middle, f'rel="next" href="{last.get_absolute_url()}"')
        self.assertNotContains(self.client.get(last.get_absolute_url()), 'rel="next"')

    def test_codes_are_sequential_four_digit_hex(self):
        self.assertEqual(self.crate.code, '0001')
        self.assertEqual(self.other_crate.code, '0002')
        self.assertEqual(format_code(26), '001A')
        self.assertEqual(format_code(0xFFFF), 'FFFF')

    def test_0000_is_dev_null_and_never_assigned_to_a_new_crate(self):
        self.assertEqual(Crate.objects.get(code='0000').name, '/dev/null')
        self.assertContains(self.client.get('/0000'), '/dev/null')
        Crate.objects.all().delete()
        self.assertEqual(Crate.objects.create(name='Erste').code, '0001')

    def test_numbering_continues_in_hex_after_nine(self):
        Crate.objects.create(name='Vorgänger', code='0009')
        self.assertEqual(Crate.objects.create(name='Zehnte').code, '000A')
        Crate.objects.create(name='Vorgänger', code='00FF')
        self.assertEqual(Crate.objects.create(name='Nächste').code, '0100')

    def test_code_survives_editing(self):
        self.crate.name = 'Umbenannt'
        self.crate.save()
        self.assertEqual(self.crate.code, '0001')

    def test_numbers_run_out_after_ffff(self):
        Crate.objects.create(name='Letzte', code='FFFF')
        with self.assertRaises(OverflowError):
            Crate.objects.create(name='Zu viel')

    def test_scan_url_ends_with_code(self):
        self.assertEqual(self.crate.get_absolute_url(), f'/{self.crate.code}')

    def test_scan_requires_login_and_returns_to_crate(self):
        self.client.logout()
        url = self.crate.get_absolute_url()
        response = self.client.get(url)
        self.assertRedirects(response, f"{reverse('login')}?next={url}")

    def test_detail_shows_content_and_accepts_short_code(self):
        response = self.client.get('/1')
        self.assertContains(response, 'HDMI-Kabel')
        self.assertContains(response, 'alice')

    def test_detail_opens_editing_with_the_hotkey_e(self):
        response = self.client.get(self.crate.get_absolute_url())
        url = reverse('crates:update', args=[self.crate.code])
        self.assertContains(response, f'href="{url}" data-hotkey="e"')
        self.assertContains(response, 'crates/hotkeys.js')
        self.assertContains(response, f'href="{reverse("crates:move", args=[self.crate.code])}" data-hotkey="m"')
        self.assertNotContains(response, 'data-hotkey="c"')
        self.make_manager()
        response = self.client.get(self.crate.get_absolute_url())
        self.assertContains(response, f'href="{reverse("crates:create")}?from={self.crate.code}" data-hotkey="c"')

    def test_form_focuses_its_topmost_field(self):
        response = self.client.get(reverse('crates:update', args=[self.crate.code]))
        self.assertContains(response, 'autofocus', count=1)
        self.assertRegex(response.content.decode(), r'<input[^>]*name="name"[^>]*autofocus')
        self.make_manager()
        response = self.client.get(reverse('crates:template-create'))
        self.assertContains(response, 'autofocus', count=1)
        self.assertRegex(response.content.decode(), r'<input[^>]*name="label"[^>]*autofocus')

    def test_unknown_code_is_404(self):
        self.assertEqual(self.client.get('/0BAD').status_code, 404)

    def test_lowercase_code_opens_crate(self):
        crate = Crate.objects.create(name='Hex', code='00AF')
        crate.responsible.add(self.member)
        self.assertContains(self.client.get('/00af'), 'Hex')

    def test_search_finds_crate_by_code(self):
        response = self.client.get(reverse('crates:list'), {'q': '2'})
        self.assertContains(response, 'Werkzeug')
        self.assertNotContains(response, 'Kabelkiste')

    def test_search_finds_crate_by_content(self):
        response = self.client.get(reverse('crates:list'), {'q': 'hdmi'})
        self.assertContains(response, 'Kabelkiste')
        self.assertNotContains(response, 'Werkzeug')

    def test_clone_starts_with_the_details_of_the_source(self):
        self.make_manager()
        location = Location.objects.create(name='Mainhall')
        tag = Tag.objects.create(scope='eva', value='40c3')
        Crate.objects.filter(pk=self.crate.pk).update(
            description='alles mit Stecker', crate_type=box(), location=location,
            needs_attention=True, attention_note='Deckel fehlt',
        )
        self.crate.tags.add(tag)
        self.crate.responsible.add(self.other)
        url = f"{reverse('crates:create')}?from={self.crate.code.lower()}"
        # offered in the detail view and in the list
        self.assertContains(self.client.get(self.crate.get_absolute_url()), f'?from={self.crate.code}"')
        self.assertContains(self.client.get(reverse('crates:list')), f'?from={self.crate.code}"')
        response = self.client.get(url)
        form = response.context['form']
        self.assertEqual(form['name'].value(), 'Kabelkiste')
        self.assertEqual(form['description'].value(), 'alles mit Stecker')
        self.assertEqual(form['crate_type'].value(), box().pk)
        self.assertEqual(form['location'].value(), location.pk)
        self.assertEqual(set(form['responsible'].value()), {self.member.pk, self.other.pk})
        self.assertEqual(form['tags'].value(), [tag.pk])
        # the problem belongs to the one box
        self.assertFalse(form['needs_attention'].value())
        self.assertContains(response, 'Inhalt mitkopieren (1 Position)')

        response = self.client.post(url, {
            'name': 'Kabelkiste 2', 'crate_type': box().pk, 'location': location.pk,
            'responsible': [self.member.pk, self.other.pk], 'tags': [tag.pk], 'copy_items': 'on',
        })
        clone = Crate.objects.get(name='Kabelkiste 2')
        self.assertRedirects(response, clone.get_absolute_url())
        self.assertNotEqual(clone.code, self.crate.code)
        self.assertEqual([(item.name, item.quantity) for item in clone.items.all()], [('HDMI-Kabel', 4)])
        self.assertEqual(list(clone.tags.all()), [tag])
        # the source keeps what it had, and the history says where the clone comes from
        self.assertEqual(self.crate.items.count(), 1)
        self.assertEqual(revisions_of(clone).first().comment, f'Crate angelegt als Kopie von {self.crate.code}')

    def test_clone_without_the_items(self):
        self.make_manager()
        url = f"{reverse('crates:create')}?from={self.crate.code}"
        self.client.post(url, {'name': 'Leere Schwester', 'crate_type': box().pk})
        self.assertEqual(Crate.objects.get(name='Leere Schwester').items.count(), 0)
        # a crate without items offers no copying of them
        self.assertNotContains(
            self.client.get(f"{reverse('crates:create')}?from={self.other_crate.code}"), 'Inhalt mitkopieren',
        )

    def test_clone_is_for_managers_and_existing_crates_only(self):
        url = reverse('crates:create')
        self.assertEqual(self.client.get(f'{url}?from={self.crate.code}').status_code, 403)
        self.assertNotContains(self.client.get(self.crate.get_absolute_url()), '?from=')
        self.assertNotContains(self.client.get(reverse('crates:list')), '?from=')
        self.make_manager()
        for code in ('0FFF', '0000', 'zzzz', ''):
            self.assertEqual(self.client.get(f'{url}?from={code}').status_code, 404, code)
        self.assertNotContains(self.client.get(reverse('crates:detail', args=['0000'])), '?from=')

    def test_template_leer_exists_and_fills_the_form(self):
        self.make_manager()
        template = CrateTemplate.objects.get(label='leer')
        self.assertEqual([member.username for member in template.responsible.all()], ['unbecannt'])
        # the form for a new crate offers the templates
        url = f"{reverse('crates:create')}?template={template.pk}"
        self.assertContains(self.client.get(reverse('crates:create')), f'href="{url}"')
        form = self.client.get(url).context['form']
        self.assertEqual(form['name'].value(), 'leer')
        self.assertEqual(form['crate_type'].value(), CrateType.custom().pk)
        self.assertEqual(form['responsible'].value(), [get_user_model().unknown().pk])

        response = self.client.post(url, {'name': 'leer', 'crate_type': CrateType.custom().pk, 'count': '1'})
        crate = Crate.objects.order_by('-code').first()
        self.assertRedirects(response, crate.get_absolute_url())
        self.assertEqual([member.username for member in crate.responsible.all()], ['unbecannt'])
        self.assertEqual(revisions_of(crate).first().comment, 'Crate angelegt aus Vorlage „leer“')
        for value in ('999999', 'x'):
            self.assertEqual(self.client.get(f"{reverse('crates:create')}?template={value}").status_code, 404)

    def test_count_creates_several_crates_and_shows_them_checked(self):
        self.make_manager()
        tag = Tag.objects.create(scope='eva', value='40c3')
        before = set(Crate.objects.values_list('code', flat=True))
        response = self.client.post(reverse('crates:create'), {
            'name': 'leer', 'crate_type': box().pk, 'tags': [tag.pk], 'count': '3',
        }, follow=True)
        created = list(Crate.objects.exclude(code__in=before).order_by('code'))
        self.assertEqual(len(created), 3)
        self.assertEqual(len({crate.code for crate in created}), 3)
        for crate in created:
            self.assertEqual((crate.name, crate.crate_type), ('leer', box()))
            self.assertEqual(list(crate.tags.all()), [tag])
            self.assertEqual([member.username for member in crate.responsible.all()], ['unbecannt'])
            self.assertEqual(revisions_of(crate).count(), 1)
        # the list shows exactly these, checked for printing
        target = f"{reverse('crates:list')}?{'&'.join(f'c={crate.code}' for crate in created)}"
        self.assertRedirects(response, target)
        page = response
        self.assertEqual([crate.code for crate in page.context['object_list']], [crate.code for crate in created])
        self.assertContains(page, ' checked aria-label=', count=3)
        self.assertContains(page, f'3 Crates angelegt: {created[0].code} bis {created[-1].code}.')

    def test_count_has_limits_and_copies_items_into_every_clone(self):
        self.make_manager()
        number = Crate.objects.count()
        for count in ('0', '51'):
            response = self.client.post(reverse('crates:create'), {'name': 'zu viele', 'crate_type': box().pk, 'count': count})
            self.assertEqual(response.status_code, 200)
        self.assertEqual(Crate.objects.count(), number)
        url = f"{reverse('crates:create')}?from={self.crate.code}"
        self.client.post(url, {'name': 'Kabelkiste', 'crate_type': box().pk, 'copy_items': 'on', 'count': '2'})
        clones = Crate.objects.filter(name='Kabelkiste').exclude(pk=self.crate.pk)
        self.assertEqual([crate.items.get().name for crate in clones], ['HDMI-Kabel', 'HDMI-Kabel'])
        # editing a crate offers no count
        self.assertNotContains(self.client.get(reverse('crates:update', args=[self.crate.code])), 'name="count"')

    def test_managers_keep_the_templates(self):
        urls = [reverse('crates:templates'), reverse('crates:template-create')]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.make_manager()
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200)
        location = Location.objects.create(name='Mainhall')
        response = self.client.post(reverse('crates:template-create'), {
            'label': 'Kabel', 'name': 'Kabelkiste', 'crate_type': box().pk, 'location': location.pk,
            'responsible': [self.member.pk],
        })
        self.assertRedirects(response, reverse('crates:templates'))
        template = CrateTemplate.objects.get(label='Kabel')
        self.assertEqual((template.name, template.location, list(template.responsible.all())), ('Kabelkiste', location, [self.member]))
        self.assertContains(self.client.get(reverse('crates:templates')), 'Kabelkiste')
        # a second one of the same name is refused
        self.client.post(reverse('crates:template-create'), {'label': 'Kabel', 'name': 'x', 'crate_type': box().pk})
        self.assertEqual(CrateTemplate.objects.filter(label='Kabel').count(), 1)

        edit = reverse('crates:template-update', args=[template.pk])
        self.assertEqual(self.client.get(edit).status_code, 200)
        self.client.post(edit, {'label': 'Kabel', 'name': 'Strippen', 'crate_type': box().pk})
        template.refresh_from_db()
        self.assertEqual(template.name, 'Strippen')
        self.assertEqual([member.username for member in template.responsible.all()], ['unbecannt'])

        delete = reverse('crates:template-delete', args=[template.pk])
        self.assertEqual(self.client.get(delete).status_code, 405)
        self.assertRedirects(self.client.post(delete), reverse('crates:templates'))
        self.assertFalse(CrateTemplate.objects.filter(label='Kabel').exists())

    def test_template_items_are_kept_in_its_form(self):
        self.make_manager()
        create = reverse('crates:template-create')
        self.assertContains(self.client.get(create), 'name="item_name"')
        data = {'label': 'Kabel', 'name': 'Kabelkiste', 'crate_type': box().pk}
        # rows without a name are dropped, a missing quantity means one
        response = self.client.post(create, {
            **data, 'item_quantity': ['4', '', '1', '1'], 'item_name': ['HDMI-Kabel', ' Kaltgerätekabel ', '', ''],
            'item_note': ['2 m', '', '', ''],
        })
        self.assertRedirects(response, reverse('crates:templates'))
        template = CrateTemplate.objects.get(label='Kabel')
        self.assertEqual(
            [(item.quantity, item.name, item.note) for item in template.items.all()],
            [(4, 'HDMI-Kabel', '2 m'), (1, 'Kaltgerätekabel', '')],
        )
        self.assertContains(self.client.get(reverse('crates:templates')), '4 × HDMI-Kabel')
        edit = reverse('crates:template-update', args=[template.pk])
        self.assertContains(self.client.get(edit), 'value="HDMI-Kabel"')
        # a note without a name or a quantity that is no number is refused, and nothing changes
        for rows in (
            {'item_quantity': ['1'], 'item_name': [''], 'item_note': ['wozu?']},
            {'item_quantity': ['viele'], 'item_name': ['Adapter'], 'item_note': ['']},
            {'item_quantity': ['-1'], 'item_name': ['Adapter'], 'item_note': ['']},
        ):
            response = self.client.post(edit, {**data, **rows})
            self.assertContains(response, 'Bitte den Inhalt prüfen.')
            self.assertEqual(template.items.count(), 2)
        # saving replaces the items by the rows of the form
        self.client.post(edit, {**data, 'item_quantity': ['2'], 'item_name': ['Adapter'], 'item_note': ['']})
        self.assertEqual([str(item) for item in template.items.all()], ['2 × Adapter'])
        self.client.post(edit, data)
        self.assertEqual(template.items.count(), 0)

    def test_crate_from_a_template_starts_with_its_items(self):
        self.make_manager()
        template = CrateTemplate.objects.create(label='Kabel', name='Kabelkiste', crate_type=box())
        template.items.create(name='HDMI-Kabel', quantity=4, note='2 m')
        url = f"{reverse('crates:create')}?template={template.pk}"
        self.assertContains(self.client.get(url), 'Inhalt der Vorlage übernehmen (1 Position)')
        data = {'name': 'Kabelkiste', 'crate_type': box().pk}
        before = set(Crate.objects.values_list('pk', flat=True))
        self.client.post(url, {**data, 'copy_items': 'on', 'count': '2'})
        crates = Crate.objects.exclude(pk__in=before)
        self.assertEqual(
            [[(item.quantity, item.name, item.note) for item in crate.items.all()] for crate in crates],
            [[(4, 'HDMI-Kabel', '2 m')]] * 2,
        )
        # the history of the new crate shows the items too
        self.assertEqual(revisions_of(crates[0]).count(), 1)
        # unchecked: an empty crate
        before = set(Crate.objects.values_list('pk', flat=True))
        self.client.post(url, data)
        self.assertEqual(Crate.objects.exclude(pk__in=before).get().items.count(), 0)
        # the template "leer" has no items and offers nothing to take over
        empty = CrateTemplate.objects.get(label='leer')
        self.assertNotContains(self.client.get(f"{reverse('crates:create')}?template={empty.pk}"), 'copy_items')

    def test_crate_can_be_saved_as_a_template(self):
        tag = Tag.objects.create(scope='eva', value='40c3')
        self.crate.tags.add(tag)
        edit = reverse('crates:update', args=[self.crate.code])
        url = f"{reverse('crates:template-create')}?from={self.crate.code}"
        # managers only
        self.assertNotContains(self.client.get(edit), url)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.make_manager()
        self.assertContains(self.client.get(edit), f'href="{url}"')
        response = self.client.get(url)
        form = response.context['form']
        self.assertEqual((form['label'].value(), form['name'].value()), (self.crate.name, self.crate.name))
        self.assertEqual(form['tags'].value(), [tag.pk])
        self.assertContains(response, 'value="HDMI-Kabel"')
        response = self.client.post(url, {
            'label': 'Kabel', 'name': self.crate.name, 'crate_type': box().pk, 'tags': [tag.pk],
            'item_quantity': ['4'], 'item_name': ['HDMI-Kabel'], 'item_note': [''],
        })
        self.assertRedirects(response, reverse('crates:templates'))
        template = CrateTemplate.objects.get(label='Kabel')
        self.assertEqual([str(item) for item in template.items.all()], ['4 × HDMI-Kabel'])
        self.assertEqual(list(template.tags.all()), [tag])
        # the crate keeps what it had
        self.assertEqual(self.crate.items.count(), 1)
        for code in ('0000', '0FFF', 'zzzz'):
            self.assertEqual(self.client.get(f"{reverse('crates:template-create')}?from={code}").status_code, 404, code)

    def test_scanner_page(self):
        url = reverse('crates:scan')
        self.assertEqual(url, '/scan/')
        self.assertContains(self.client.get(reverse('crates:list')), f'href="{url}"')
        response = self.client.get(url)
        self.assertContains(response, 'data-hosts="testserver"')
        self.assertContains(response, 'data-crate-url="/0000"')
        with self.settings(PUBLIC_BASE_URL='https://crates.c-base.org'):
            self.assertContains(self.client.get(url), 'data-hosts="crates.c-base.org testserver"')
        self.client.logout()
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")

    def test_scanner_offers_the_scan_modes_and_posts_in_one(self):
        plain = reverse('crates:scan')
        url = f'{plain}?mode=verladen'
        page = self.client.get(plain)
        # without a mode the crate is opened: nothing to post to, no list
        for text in (f'href="{url}"', f'href="{plain}?mode=entladen"', f'href="{plain}" aria-current="page"'):
            self.assertContains(page, text)
        for text in ('data-action-url', 'id="scan-list"', 'id="scan-nfc"', 'scanner acting'):
            self.assertNotContains(page, text)
        scanner = self.client.get(url)
        for text in ('<h1>Verladen</h1>', 'status:verladen', 'data-hosts="testserver"', f'data-action-url="{url}"', 'data-csrf="',
                     'id="scan-nfc" hidden', 'id="scan-list"', 'scanner acting', f'href="{url}" aria-current="page"'):
            self.assertContains(scanner, text)
        self.assertContains(self.client.get(f'{plain}?mode=entladen'), '<h1>Entladen</h1>')
        self.assertEqual(self.client.get(f'{plain}?mode=gibtsnicht').status_code, 404)
        # posting needs a mode
        self.assertEqual(self.client.post(plain, {'code': self.crate.code}).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.post(url, {'code': self.crate.code}).status_code, 302)
        self.assertFalse(self.crate.tags.exists())

    def test_scanning_in_mode_verladen_tags_the_crate_once_and_records_it(self):
        url = reverse('crates:scan') + '?mode=verladen'
        self.assertFalse(Tag.objects.filter(scope='status').exists())
        # the ID comes as the label spells it, in any case
        answer = self.client.post(url, {'code': self.crate.code.lower()})
        self.assertEqual(answer.json(), {
            'ok': True, 'code': self.crate.code, 'name': 'Kabelkiste', 'changed': True, 'message': 'verladen',
        })
        self.assertEqual([str(tag) for tag in self.crate.tags.all()], ['status:verladen'])
        newest = revisions_of(self.crate)[0]
        self.assertEqual(newest.comment, 'Scan „Verladen“ – Tags gesetzt: status:verladen')
        self.assertEqual(newest.user, self.member)
        # a second scan changes and records nothing
        count = len(revisions_of(self.crate))
        again = self.client.post(url, {'code': self.crate.code}).json()
        self.assertEqual((again['changed'], again['message']), (False, 'war schon verladen'))
        self.assertEqual(len(revisions_of(self.crate)), count)
        self.assertEqual(Tag.objects.filter(scope='status', value='verladen').count(), 1)
        # other crates are untouched; unknown and malformed IDs are told apart
        self.assertFalse(self.other_crate.tags.exists())
        missing = self.client.post(url, {'code': 'FFFE'})
        self.assertEqual((missing.status_code, missing.json()['message']), (404, 'Die Crate FFFE gibt es nicht.'))
        for bad in ('', 'unsinn', '12345'):
            self.assertEqual(self.client.post(url, {'code': bad}).status_code, 400)

    def test_scanning_in_mode_entladen_takes_the_tag_away_again(self):
        load, unload = (reverse('crates:scan') + f'?mode={mode}' for mode in ('verladen', 'entladen'))
        other = Tag.objects.create(scope='eva', value='40c3')
        self.crate.tags.add(other)
        # not loaded: nothing to do, and the tag is not created for it
        answer = self.client.post(unload, {'code': self.crate.code}).json()
        self.assertEqual((answer['changed'], answer['message']), (False, 'war nicht verladen'))
        self.assertFalse(Tag.objects.filter(scope='status').exists())
        self.client.post(load, {'code': self.crate.code})
        answer = self.client.post(unload, {'code': self.crate.code}).json()
        self.assertEqual((answer['changed'], answer['message']), (True, 'entladen'))
        # only the status goes, other tags stay
        self.assertEqual([str(tag) for tag in self.crate.tags.all()], ['eva:40c3'])
        self.assertEqual(revisions_of(self.crate)[0].comment, 'Scan „Entladen“ – Tags entfernt: status:verladen')

    def test_scan_mode_tagging_sets_or_removes_the_chosen_tags(self):
        url = reverse('crates:scan')
        for name in ('transport:1', 'transport:2', 'eva:40c3'):
            Tag.objects.create(scope=name.split(':')[0], value=name.split(':')[1])
        # without tags the camera stays off and nothing is accepted
        page = self.client.get(url, {'mode': 'tagging'})
        for text in ('<h1>Tagging</h1>', 'data-idle', 'Erst die Tags wählen', 'name="tag" value="transport:1"',
                     '<option value="add" selected>', 'exclusive: form.elements.action.value'):
            self.assertContains(page, text)
        self.assertNotContains(page, 'data-action-url')
        refused = self.client.post(f'{url}?mode=tagging', {'code': self.crate.code})
        self.assertEqual((refused.status_code, refused.json()['message']), (400, 'Erst die Tags wählen, dann startet die Kamera.'))
        # tags that do not exist are no choice either
        self.assertContains(self.client.get(url, {'mode': 'tagging', 'tag': 'gibts:nicht'}), 'data-idle')

        # with tags the scanner posts to the address that carries them
        setting = f'{url}?mode=tagging&action=add&tag=transport%3A2&tag=eva%3A40c3'
        page = self.client.get(setting)
        self.assertContains(page, f'data-action-url="{setting.replace("&", "&amp;")}"')
        self.assertContains(page, 'name="tag" value="transport:2" checked')
        self.assertNotContains(page, 'data-idle')
        self.crate.tags.add(Tag.find('transport:1'))
        answer = self.client.post(setting, {'code': self.crate.code}).json()
        self.assertEqual((answer['changed'], answer['message']), (True, 'transport:2, eva:40c3 gesetzt'))
        # one tag per scope: transport:1 made way
        self.assertEqual([str(tag) for tag in self.crate.tags.all()], ['eva:40c3', 'transport:2'])
        self.assertEqual(
            revisions_of(self.crate)[0].comment,
            'Scan „Tagging“ – Tags gesetzt: transport:2, eva:40c3; Tags entfernt: transport:1',
        )
        again = self.client.post(setting, {'code': self.crate.code}).json()
        self.assertEqual((again['changed'], again['message']), (False, 'hatte transport:2, eva:40c3 schon'))

        removing = f'{url}?mode=tagging&action=remove&tag=transport%3A2&tag=transport%3A1'
        self.assertContains(self.client.get(removing), '<option value="remove" selected>')
        answer = self.client.post(removing, {'code': self.crate.code}).json()
        self.assertEqual((answer['changed'], answer['message']), (True, 'transport:2, transport:1 entfernt'))
        self.assertEqual([str(tag) for tag in self.crate.tags.all()], ['eva:40c3'])
        answer = self.client.post(removing, {'code': self.crate.code}).json()
        self.assertEqual((answer['changed'], answer['message']), (False, 'hatte transport:2, transport:1 nicht'))

        # two tags of one scope cannot both be set
        clash = f'{url}?mode=tagging&tag=transport%3A1&tag=transport%3A2'
        self.assertContains(self.client.get(clash), 'Pro Bereich geht nur ein Tag.')
        self.assertEqual(self.client.post(clash, {'code': self.crate.code}).status_code, 400)
        self.assertEqual([str(tag) for tag in self.crate.tags.all()], ['eva:40c3'])
        self.assertEqual(Tag.objects.count(), 3)

    def test_scan_mode_auswaehlen_collects_crates_for_the_list_and_changes_nothing(self):
        url = reverse('crates:scan') + '?mode=auswaehlen'
        page = self.client.get(url)
        for text in ('<h1>Auswählen</h1>', 'data-keep="scan-auswaehlen"', f'data-list-url="{reverse("crates:list")}"',
                     'id="scan-to-list"', 'id="scan-clear"', f'data-action-url="{url}"'):
            self.assertContains(page, text)
        # the other modes offer the way into the list too, but keep nothing
        other = self.client.get(reverse('crates:scan') + '?mode=verladen')
        self.assertContains(other, 'id="scan-to-list"')
        self.assertNotContains(other, 'data-keep')
        self.assertNotContains(other, 'id="scan-clear"')
        count = len(revisions_of(self.crate))
        answer = self.client.post(url, {'code': self.crate.code}).json()
        self.assertEqual(answer, {'ok': True, 'code': self.crate.code, 'name': 'Kabelkiste', 'changed': True, 'message': 'ausgewählt'})
        self.assertFalse(self.crate.tags.exists())
        self.assertEqual(len(revisions_of(self.crate)), count)
        self.assertEqual(self.client.post(url, {'code': 'FFFE'}).status_code, 404)
        # what "In die Liste übernehmen" opens: exactly these crates, checked for printing
        listed = self.client.get(reverse('crates:list'), {'c': [self.crate.code, self.other_crate.code]})
        self.assertEqual(list(listed.context['object_list']), [self.crate, self.other_crate])
        self.assertContains(listed, f'name="c" value="{self.crate.code}" checked')

    def test_menu_keeps_locations_tags_templates_and_labels_under_verwalten(self):
        pages = {name: reverse(f'crates:{name}') for name in ('locations', 'tags', 'templates', 'extra-labels', 'signs')}
        menu = self.client.get(reverse('crates:list'))
        self.assertContains(menu, 'data-bs-toggle="dropdown" aria-expanded="false">verwalten</button>')
        # everyone prints labels; the rest is kept by managers
        self.assertContains(menu, f'<a class="dropdown-item" href="{pages["extra-labels"]}">labels</a>')
        self.assertContains(menu, f'<a class="dropdown-item" href="{pages["signs"]}">cigns</a>')
        for name in ('locations', 'tags', 'templates'):
            self.assertNotContains(menu, f'href="{pages[name]}"')
        self.make_manager()
        menu = self.client.get(reverse('crates:list'))
        for name, label in (
            ('locations', 'lagerorte'), ('tags', 'tags'), ('templates', 'vorlagen'), ('extra-labels', 'labels'), ('signs', 'cigns'),
        ):
            self.assertContains(menu, f'<a class="dropdown-item" href="{pages[name]}">{label}</a>')
            self.assertNotContains(menu, f'<a class="nav-link" href="{pages[name]}"')

    def test_mine_filter(self):
        response = self.client.get(reverse('crates:list'), {'mine': '1'})
        self.assertContains(response, 'Kabelkiste')
        self.assertNotContains(response, 'Werkzeug')

    def test_create_crate_with_multiple_responsible(self):
        self.make_manager()
        response = self.client.post(reverse('crates:create'), {
            'name': 'Lötkram', 'crate_type': box().pk,
            'responsible': [self.member.pk, self.other.pk],
        })
        crate = Crate.objects.get(name='Lötkram')
        self.assertRedirects(response, crate.get_absolute_url())
        self.assertEqual(crate.responsible.count(), 2)

    def test_crate_without_responsible_member_belongs_to_unbecannt(self):
        self.make_manager()
        self.client.post(reverse('crates:create'), {'name': 'Herrenlos', 'crate_type': box().pk})
        crate = Crate.objects.get(name='Herrenlos')
        self.assertEqual([member.username for member in crate.responsible.all()], ['unbecannt'])
        self.assertContains(self.client.get(crate.get_absolute_url()), 'unbecannt')

    def test_unbecannt_goes_away_as_soon_as_a_member_is_responsible(self):
        self.make_manager()
        unknown = get_user_model().unknown()
        data = {'name': 'Gefunden', 'crate_type': box().pk, 'responsible': [unknown.pk, self.member.pk]}
        self.client.post(reverse('crates:create'), data)
        crate = Crate.objects.get(name='Gefunden')
        self.assertEqual(list(crate.responsible.all()), [self.member])
        # … and comes back when the last member is removed
        self.client.post(reverse('crates:update', args=[crate.code]), {'name': 'Gefunden', 'crate_type': box().pk})
        self.assertEqual(list(crate.responsible.all()), [unknown])

    def test_unbecannt_is_a_placeholder_that_cannot_log_in_and_heads_the_list(self):
        self.make_manager()
        unknown = get_user_model().unknown()
        self.assertFalse(unknown.is_active)
        self.assertFalse(unknown.has_usable_password())
        self.assertTrue(unknown.is_unknown)
        self.assertEqual(get_user_model().objects.filter(username='unbecannt').count(), 1)
        response = self.client.get(reverse('crates:create'))
        choices = [str(label) for _, label in response.context['form'].fields['responsible'].choices]
        self.assertEqual(choices[0], 'unbecannt')
        self.assertContains(response, f'data-unknown="{unknown.pk}"')

    def shown_members(self, response):
        return [label for _, label in response.context['form'].fields['responsible'].widget.choices]

    def test_form_shows_only_unbecannt_oneself_and_the_chosen_members_as_checkboxes(self):
        self.make_manager()
        response = self.client.get(reverse('crates:create'))
        self.assertEqual(self.shown_members(response), ['unbecannt', 'alice'])
        self.assertNotContains(response, f'name="responsible" value="{self.other.pk}"')
        self.assertContains(response, f'data-search-url="{reverse("crates:member-search")}"')
        # on someone else's crate its responsible members are shown as well
        response = self.client.get(reverse('crates:update', args=[self.other_crate.code]))
        self.assertEqual(self.shown_members(response), ['unbecannt', 'alice', 'bob'])
        self.assertContains(response, f'value="{self.other.pk}"')
        # after a form error the ones chosen via the search stay
        response = self.client.post(reverse('crates:create'), {'name': '', 'responsible': [self.other.pk, 'x']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.shown_members(response), ['unbecannt', 'alice', 'bob'])

    def test_member_search_finds_by_any_part_of_the_name(self):
        carol = get_user_model().objects.create_user('carol', password='pw', first_name='Carol', last_name='Danvers')
        url = reverse('crates:member-search')

        def found(query):
            return [member['username'] for member in self.client.get(url, {'q': query}).json()['results']]

        self.assertEqual(found('LIC'), ['alice'])
        self.assertEqual(found('dan car'), ['carol'])
        self.assertEqual(found('o'), ['bob', 'carol'])
        self.assertEqual(self.client.get(url, {'q': 'car'}).json()['results'], [
            {'id': carol.pk, 'label': 'Carol Danvers', 'username': 'carol'},
        ])
        # the placeholder is always there as a checkbox and never a search hit
        self.assertEqual(found('unbe'), [])
        self.assertEqual(found(''), [])
        self.assertEqual(found('zzz'), [])
        self.client.logout()
        self.assertEqual(self.client.get(url, {'q': 'a'}).status_code, 302)

    def test_managers_reserve_members_who_never_logged_in(self):
        url, users = reverse('crates:member-add'), get_user_model().objects
        # only managers get the offer and may reserve
        self.assertNotContains(self.client.get(reverse('crates:update', args=[self.crate.code])), 'data-add-url')
        self.assertEqual(self.client.post(url, {'username': 'dave'}).status_code, 403)
        self.assertFalse(users.filter(username='dave').exists())
        self.member.groups.add(Group.objects.get(name='Manager'))
        self.assertContains(self.client.get(reverse('crates:create')), f'data-add-url="{url}"')

        response = self.client.post(url, {'username': ' dave '})
        dave = users.get(username='dave')
        self.assertEqual(response.json(), {'id': dave.pk, 'label': 'dave (noch nie angemeldet)', 'username': 'dave'})
        self.assertTrue(dave.is_pending)
        self.assertFalse(dave.has_usable_password())
        self.assertEqual(dave.email_address, 'dave@c-base.org')
        # a second time, even spelled differently, creates no second account
        self.assertEqual(self.client.post(url, {'username': 'Dave'}).json()['id'], dave.pk)
        self.assertEqual(self.client.post(url, {'username': 'BOB'}).json(), {'id': self.other.pk, 'label': 'bob', 'username': 'bob'})
        self.assertEqual(users.filter(username__iexact='dave').count(), 1)
        for bad in ['', 'zwei worte', 'a@b', 'unbecannt', 'Unbecannt', 'x' * 65]:
            self.assertEqual(self.client.post(url, {'username': bad}).status_code, 400, bad)

        # the reserved member can be chosen and is marked in search and form
        found = self.client.get(reverse('crates:member-search'), {'q': 'dav'}).json()['results']
        self.assertEqual([member['label'] for member in found], ['dave (noch nie angemeldet)'])
        data = {'name': 'Für Dave', 'crate_type': box().pk, 'responsible': [dave.pk]}
        self.client.post(reverse('crates:create'), data)
        crate = Crate.objects.get(name='Für Dave')
        self.assertEqual(list(crate.responsible.all()), [dave])
        response = self.client.get(reverse('crates:update', args=[crate.code]))
        self.assertIn('dave (noch nie angemeldet)', self.shown_members(response))

    def make_tags(self, names):
        return [Tag.objects.get_or_create(scope=scope, value=value)[0] for scope, value in Tag.parse_many(names)]

    def tag(self, crate, names):
        """Saves the crate through the form with exactly these tags."""
        responsible = list(crate.responsible.values_list('pk', flat=True))
        tags = [tag.pk for tag in self.make_tags(names)]
        data = {'name': crate.name, 'crate_type': crate.crate_type_id, 'responsible': responsible, 'tags': tags}
        return self.client.post(reverse('crates:update', args=[crate.code]), data)

    def listed(self, **query):
        return list(self.client.get(reverse('crates:list'), query).context['object_list'])

    def test_tags_are_picked_from_the_fixed_selection_and_shown(self):
        self.make_tags('eva:40c3 eva:camp transport:1')
        form = self.client.get(reverse('crates:update', args=[self.crate.code])).context['form']
        self.assertEqual([label for _, label in form.fields['tags'].choices], ['eva:40c3', 'eva:camp', 'transport:1'])
        self.assertLess(list(form.fields).index('tags'), list(form.fields).index('needs_attention'))
        self.tag(self.crate, 'eva:40c3 transport:1')
        self.assertEqual([str(tag) for tag in self.crate.tags.all()], ['eva:40c3', 'transport:1'])
        response = self.client.get(self.crate.get_absolute_url())
        self.assertContains(response, f'href="{reverse("crates:list")}?tag=transport%3A1"')
        self.assertContains(self.client.get(reverse('crates:list')), '<span class="scope">eva:</span>40c3')
        # the form creates no new tag
        data = {'name': self.crate.name, 'crate_type': self.crate.crate_type_id, 'tags': [9999]}
        response = self.client.post(reverse('crates:update', args=[self.crate.code]), data)
        self.assertContains(response, 'field-error')
        self.assertEqual(Tag.objects.count(), 3)

    def test_what_is_not_a_scoped_tag_is_rejected(self):
        for bad in ['40c3', 'eva:', ':40c3', 'eva:40c3:x', 'eva:40 c3', 'e' * 31 + ':x']:
            with self.assertRaises(ValueError, msg=bad):
                Tag.parse_many(f'transport:1 {bad}')
        self.assertEqual(Tag.parse_many('EVA:40c3, transport:1  eva:40c3'), [('eva', '40c3'), ('transport', '1')])

    def test_tags_stay_when_no_crate_carries_them(self):
        self.tag(self.crate, 'eva:40c3 transport:1')
        self.tag(self.crate, '')
        self.assertEqual(self.crate.tags.count(), 0)
        self.assertEqual([str(tag) for tag in Tag.objects.all()], ['eva:40c3', 'transport:1'])
        self.assertContains(self.client.get(reverse('crates:list')), '<option value="transport:1">')

    def manage(self, **data):
        return self.client.post(reverse('crates:tags'), data, follow=True)

    def test_managers_add_rename_and_delete_tags(self):
        url = reverse('crates:tags')
        # managers only: no link, no access
        self.assertNotContains(self.client.get(reverse('crates:list')), f'href="{url}"')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {'action': 'add', 'names': 'eva:40c3'}).status_code, 403)
        self.assertEqual(Tag.objects.count(), 0)
        self.member.groups.add(Group.objects.get(name='Manager'))
        self.assertContains(self.client.get(reverse('crates:list')), f'href="{url}"')
        self.assertContains(self.client.get(reverse('crates:create')), 'Tags verwalten')

        response = self.manage(action='add', names='EVA:40c3 transport:1, transport:2')
        self.assertContains(response, 'Angelegt: eva:40c3, transport:1, transport:2.')
        self.assertContains(self.manage(action='add', names='eva:40c3'), 'Diese Tags gab es schon.')
        response = self.manage(action='add', names='transport:3 ohnebereich')
        self.assertContains(response, 'ist kein Tag')
        self.assertContains(response, 'value="transport:3 ohnebereich"')
        self.assertEqual([str(tag) for tag in Tag.objects.all()], ['eva:40c3', 'transport:1', 'transport:2'])

        self.tag(self.crate, 'eva:40c3 transport:1')
        self.assertContains(self.client.get(url), '1 Crate</a>')
        one = Tag.find('transport:1')
        self.assertContains(self.manage(action='rename', tag=one.pk, name='Transport:Lkw'), 'transport:1 heißt jetzt transport:lkw.')
        self.assertEqual([str(tag) for tag in self.crate.tags.all()], ['eva:40c3', 'transport:lkw'])
        self.assertContains(self.manage(action='rename', tag=one.pk, name='transport:2'), 'transport:2 gibt es schon.')
        self.assertContains(self.manage(action='rename', tag=one.pk, name='unsinn'), 'ist kein Tag')
        self.assertEqual(str(Tag.objects.get(pk=one.pk)), 'transport:lkw')

        self.assertContains(self.manage(action='delete', tag=one.pk), 'transport:lkw gelöscht.')
        self.assertEqual([str(tag) for tag in self.crate.tags.all()], ['eva:40c3'])
        self.assertEqual(self.client.post(url, {'action': 'delete', 'tag': one.pk}).status_code, 404)

    def test_managers_add_change_and_delete_locations(self):
        url = reverse('crates:locations')

        def manage(**data):
            return self.client.post(url, data, follow=True)

        # managers only: no link, no access
        self.assertNotContains(self.client.get(reverse('crates:list')), f'href="{url}"')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {'action': 'add', 'name': 'Keller'}).status_code, 403)
        self.assertEqual(Location.objects.count(), 0)
        self.make_manager()
        self.assertContains(self.client.get(reverse('crates:list')), f'href="{url}"')
        self.assertContains(self.client.get(url), 'Noch keine Lagerorte.')

        self.assertContains(manage(action='add', name='  Lager 2,  Regal C ', description='hinten links'), 'Angelegt: Lager 2, Regal C.')
        shelf = Location.objects.get()
        self.assertEqual((shelf.name, shelf.description), ('Lager 2, Regal C', 'hinten links'))
        # the same name again, also spelled differently, and an empty one are refused; the input stays
        response = manage(action='add', name='lager 2, regal c', description='vorn')
        self.assertContains(response, 'Lager 2, Regal C gibt es schon.')
        self.assertContains(response, 'value="vorn"')
        self.assertContains(manage(action='add', name='  '), 'Bitte einen Namen angeben.')
        self.assertEqual(Location.objects.count(), 1)

        # the crate form offers it, and the crate keeps it when it is renamed
        self.assertContains(self.client.get(reverse('crates:create')), 'Lager 2, Regal C')
        self.crate.location = shelf
        self.crate.save()
        self.assertContains(self.client.get(url), '1 Crate</span>')
        response = manage(action='update', location=shelf.pk, name='Keller', description='')
        self.assertContains(response, 'Lager 2, Regal C heißt jetzt Keller.')
        self.assertEqual(Crate.objects.get(pk=self.crate.pk).location.name, 'Keller')
        other = Location.objects.create(name='Dach')
        self.assertContains(manage(action='update', location=other.pk, name='KELLER'), 'Keller gibt es schon.')
        self.assertEqual(Location.objects.get(pk=other.pk).name, 'Dach')

        # deleting leaves the crate without a location
        self.assertContains(manage(action='delete', location=shelf.pk), 'Keller gelöscht.')
        self.assertIsNone(Crate.objects.get(pk=self.crate.pk).location)
        self.assertEqual(self.client.post(url, {'action': 'delete', 'location': shelf.pk}).status_code, 404)

    def test_dev_null_cannot_be_deleted(self):
        self.make_manager()
        dev_null = Crate.objects.get(code='0000')
        url = reverse('crates:delete', args=['0000'])
        # no link in the form, and neither the question nor the deletion behind the address
        self.assertNotContains(self.client.get(reverse('crates:update', args=['0000'])), url)
        self.assertContains(self.client.get(reverse('crates:update', args=[self.crate.code])), reverse('crates:delete', args=[self.crate.code]))
        for response in (self.client.get(url, follow=True), self.client.post(url, follow=True)):
            self.assertRedirects(response, dev_null.get_absolute_url())
            self.assertContains(response, 'lässt sich nicht löschen')
        # the model refuses as well, for the admin and the shell
        with self.assertRaises(ProtectedError):
            dev_null.delete()
        self.assertTrue(Crate.objects.filter(code='0000').exists())
        self.client.force_login(get_user_model().objects.create_superuser('root'))
        self.assertEqual(self.client.get(reverse('admin:crates_crate_delete', args=[dev_null.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin:crates_crate_delete', args=[self.crate.pk])).status_code, 200)

    def test_list_filters_by_tag(self):
        self.tag(self.crate, 'eva:40c3 transport:1')
        self.tag(self.other_crate, 'eva:40c3 transport:2')
        self.assertEqual(self.listed(tag='eva:40c3'), [self.crate, self.other_crate])
        self.assertEqual(self.listed(tag='Transport:2'), [self.other_crate])
        self.assertEqual(self.listed(tag=['eva:40c3', 'transport:1']), [self.crate])
        # two tags of the same scope: no crate carries both
        self.assertEqual(self.listed(tag=['transport:1', 'transport:2']), [])
        response = self.client.get(reverse('crates:list'), {'tag': ['', 'transport:2', 'Transport:2', 'eva:40c3']})
        self.assertEqual(response.context['selected_tags'], ['transport:2', 'eva:40c3'])
        self.assertContains(response, '<input type="checkbox" name="tag" value="transport:2" checked>')
        self.assertContains(response, '<input type="checkbox" name="tag" value="transport:1">')
        self.assertEqual(self.listed(tag='transport:9'), [])
        self.assertEqual(self.listed(tag='unsinn'), [])
        self.assertEqual(self.listed(tag=''), list(Crate.objects.all()))
        # the search finds tags too, and both filters apply together
        self.assertEqual(self.listed(q='40c3'), [self.crate, self.other_crate])
        self.assertEqual(self.listed(q='transport'), [self.crate, self.other_crate])
        self.assertEqual(self.listed(tag='eva:40c3', mine='1'), [self.crate])
        response = self.client.get(reverse('crates:list'), {'tag': 'eva:40c3'})
        self.assertContains(response, '2 Crates mit')
        self.assertContains(response, '<input type="checkbox" name="tag" value="eva:40c3" checked>')

    def test_search_finds_crates_by_their_responsible_members(self):
        self.assertEqual(self.listed(q='bob'), [self.other_crate])
        get_user_model().objects.filter(pk=self.other.pk).update(first_name='Robert', last_name='Tables')
        self.assertEqual(self.listed(q='robert'), [self.other_crate])
        self.assertEqual(self.listed(q='TABLES'), [self.other_crate])
        # a crate with two responsible members is still listed once, with the right number of items
        self.crate.responsible.add(self.other)
        self.assertEqual(self.listed(q='bob'), [self.crate, self.other_crate])
        self.assertEqual(self.listed(q='bob')[0].item_count, 1)

    def test_tag_filter_is_remembered_with_the_account_until_reset(self):
        url = reverse('crates:list')
        self.tag(self.crate, 'eva:40c3 transport:1')
        self.tag(self.other_crate, 'eva:40c3')
        # nothing remembered: the plain list, and no button to reset
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'tag-reset')
        # filtering is remembered – tags that do not exist are not
        self.assertEqual(self.listed(tag=['eva:40c3', 'Transport:1', 'gibts:nicht']), [])
        self.assertEqual(self.listed(tag=['eva:40c3', 'transport:1']), [self.crate])
        self.member.refresh_from_db()
        self.assertEqual(self.member.preferences['list-tags'], ['eva:40c3', 'transport:1'])
        # … and opening the list again leads back to it, in any browser, keeping the rest of the address
        self.assertRedirects(self.client.get(url), f'{url}?tag=eva%3A40c3&tag=transport%3A1')
        self.assertRedirects(self.client.get(url, {'page': '1'}), f'{url}?page=1&tag=eva%3A40c3&tag=transport%3A1')
        self.client.logout()
        self.client.force_login(self.member)
        self.assertEqual(list(self.client.get(url, follow=True).context['object_list']), [self.crate])
        # another member has a filter of their own
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(self.member)
        # a list narrowed to certain crates shows exactly those
        response = self.client.get(url, {'c': [self.other_crate.code]})
        self.assertEqual(list(response.context['object_list']), [self.other_crate])
        # taking a tag out in the form (which always sends q) is remembered as well
        self.assertEqual(self.listed(q='', tag='eva:40c3'), [self.crate, self.other_crate])
        self.assertRedirects(self.client.get(url), f'{url}?tag=eva%3A40c3')
        # the button resets: it keeps the search and forgets the tags
        response = self.client.get(url, {'q': 'kabel', 'tag': 'eva:40c3'})
        self.assertContains(response, 'class="icon-btn tag-reset" href="?q=kabel&amp;tag="')
        self.assertContains(response, 'aria-label="Tag-Filter zurücksetzen"')
        self.assertEqual(self.listed(q='kabel', tag=''), [self.crate])
        self.member.refresh_from_db()
        self.assertEqual(self.member.preferences['list-tags'], [])
        self.assertEqual(self.client.get(url).status_code, 200)
        # a remembered tag that has been deleted since is dropped
        self.listed(tag='transport:1')
        Tag.find('transport:1').delete()
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_paging_keeps_the_filters(self):
        with mock.patch('crates.views.CrateListView.paginate_by', 1):
            self.tag(self.crate, 'eva:40c3')
            self.tag(self.other_crate, 'eva:40c3')
            response = self.client.get(reverse('crates:list'), {'tag': 'eva:40c3', 'q': 'e'})
            self.assertContains(response, 'href="?tag=eva%3A40c3&amp;q=e&amp;page=2"')
            # the tag filter is remembered until it is reset
            self.client.get(reverse('crates:list'), {'tag': ''})
            response = self.client.get(reverse('crates:list'))
            self.assertContains(response, 'href="?page=2"')
            # pager above and below the list; on the first page nothing leads back
            self.assertContains(response, '<nav class="pager"', count=2)
            self.assertContains(response, 'aria-current="page" aria-label="Seite 1"')
            self.assertNotContains(response, 'aria-label="Erste Seite"')
            self.assertContains(response, 'aria-label="Letzte Seite (%d)"' % Crate.objects.count())
            self.assertContains(response, '<option value="" selected>1 pro Seite</option>', count=2)
            response = self.client.get(reverse('crates:list'), {'page': 2})
            self.assertContains(response, 'href="?page=1" title="Erste Seite"')
            self.assertContains(response, 'rel="prev"')
            # swiping and the arrow keys turn the pages, as on the detail view
            self.assertContains(response, "initSwipePaging(document.querySelector('.pager'))")

    def test_page_size_comes_from_the_address_or_the_account(self):
        url = reverse('crates:list')
        self.assertEqual(self.client.get(url).context['paginator'].per_page, 50)
        # all crates fit on the smallest page: no pager, no choice
        self.assertNotContains(self.client.get(url), 'class="pager"')
        response = self.client.get(url, {'per_page': '100'})
        self.assertEqual(response.context['paginator'].per_page, 100)
        self.assertEqual(self.client.get(url, {'per_page': '7'}).context['paginator'].per_page, 50)
        member = response.context['user']
        member.set_preference('per-page', '25')
        self.assertEqual(self.client.get(url).context['paginator'].per_page, 25)
        self.assertEqual(self.client.get(url, {'per_page': '200'}).context['paginator'].per_page, 200)
        # more crates than the smallest page holds: the choice is offered even on a single page
        with mock.patch('members.models.Member.PREFERENCES', {**member.PREFERENCES, 'per-page': ('1', '50')}):
            response = self.client.get(url, {'per_page': '50'})
            self.assertContains(response, '<option value="50" selected>50 pro Seite</option>', count=2)
            self.assertNotContains(response, 'aria-current="page"')

    def bulk(self, crates, tags, action='add', create=True, **extra):
        if create:
            self.make_tags(tags)
        data = {'c': [crate.code for crate in crates], 'tags': tags, 'action': action, **extra}
        return self.client.post(reverse('crates:bulk-tag'), data, follow=True)

    def tags_of(self, crate):
        return [str(tag) for tag in crate.tags.all()]

    def test_tags_are_set_and_removed_on_all_picked_crates(self):
        self.tag(self.crate, 'eva:40c3')
        response = self.bulk([self.crate, self.other_crate], 'Transport:1 eva:40c3', next='/?tag=eva%3A40c3')
        self.assertEqual(response.redirect_chain, [('/?tag=eva%3A40c3', 302)])
        self.assertContains(response, 'transport:1, eva:40c3 an 2 Crates gesetzt.')
        self.assertEqual(self.tags_of(self.crate), ['eva:40c3', 'transport:1'])
        self.assertEqual(self.tags_of(self.other_crate), ['eva:40c3', 'transport:1'])
        # the responsible members stay, unlike when saving through the form without a selection
        self.assertEqual(list(self.other_crate.responsible.all()), [self.other])
        # the bar offers the tags for selection
        self.assertContains(self.client.get(reverse('crates:list'), {'tag': ''}), 'id="bulk-tags"')

        response = self.bulk([self.other_crate], 'transport:1', action='remove')
        self.assertContains(response, 'transport:1 von 1 Crate entfernt.')
        self.assertEqual(self.tags_of(self.other_crate), ['eva:40c3'])
        self.assertEqual(self.tags_of(self.crate), ['eva:40c3', 'transport:1'])
        self.bulk([self.crate], 'transport:1', action='remove')
        # the tag itself stays in the selection
        self.assertTrue(Tag.objects.filter(scope='transport', value='1').exists())

    def test_a_crate_carries_one_tag_per_scope(self):
        self.make_tags('transport:1 transport:2 transport:3 eva:40c3')
        # the form does not take two of one scope and keeps what was there
        self.tag(self.crate, 'transport:1 eva:40c3')
        response = self.tag(self.crate, 'transport:1 transport:2 eva:40c3')
        self.assertContains(response, 'Pro Bereich geht nur ein Tag. Bitte entscheiden: transport:1, transport:2.')
        self.assertEqual(self.tags_of(self.crate), ['eva:40c3', 'transport:1'])
        # its picker replaces instead
        form = self.client.get(reverse('crates:update', args=[self.crate.code]))
        self.assertContains(form, 'exclusive: true')
        self.assertContains(form, 'Pro Bereich ein Tag')
        self.assertNotContains(self.client.get(reverse('crates:list')), 'exclusive: true')

        # setting a tag in the list replaces the one of the same scope, on every crate, and leaves other scopes alone
        self.tag(self.other_crate, 'transport:3')
        response = self.bulk([self.crate, self.other_crate], 'transport:2')
        self.assertContains(response, 'transport:2 an 2 Crates gesetzt. Ersetzt: transport:1, transport:3.')
        self.assertEqual(self.tags_of(self.crate), ['eva:40c3', 'transport:2'])
        self.assertEqual(self.tags_of(self.other_crate), ['transport:2'])
        # nothing to replace, nothing said about it
        self.assertNotContains(self.bulk([self.crate], 'transport:2'), 'Ersetzt')
        # two of one scope at once are refused
        response = self.bulk([self.crate], 'transport:1 transport:3')
        self.assertContains(response, 'Pro Bereich geht nur ein Tag: transport:1, transport:3.')
        self.assertEqual(self.tags_of(self.crate), ['eva:40c3', 'transport:2'])

        # templates follow the same rule
        self.make_manager()
        data = {'label': 'Fuhre', 'name': 'leer', 'crate_type': box().pk,
                'tags': [tag.pk for tag in self.make_tags('transport:1 transport:2')]}
        self.assertContains(self.client.post(reverse('crates:template-create'), data), 'Pro Bereich geht nur ein Tag.')
        self.assertFalse(CrateTemplate.objects.filter(label='Fuhre').exists())

    def test_scan_mode_replaces_another_tag_of_the_scope(self):
        self.tag(self.crate, 'status:defekt eva:40c3')
        answer = self.client.post(reverse('crates:scan') + '?mode=verladen', {'code': self.crate.code}).json()
        self.assertEqual((answer['changed'], answer['message']), (True, 'verladen'))
        self.assertEqual(self.tags_of(self.crate), ['eva:40c3', 'status:verladen'])
        self.assertEqual(
            revisions_of(self.crate)[0].comment,
            'Scan „Verladen“ – Tags gesetzt: status:verladen; Tags entfernt: status:defekt',
        )

    def test_bulk_tagging_needs_crates_and_a_known_tag(self):
        self.make_tags('eva:40c3')
        self.assertContains(self.bulk([], 'eva:40c3'), 'Bitte Crates auswählen')
        self.assertContains(self.bulk([self.crate], ''), 'Bitte Crates auswählen')
        response = self.bulk([self.crate], 'eva:40c3 transport:9 ohnebereich', create=False)
        self.assertContains(response, 'Dieses Tag gibt es nicht: transport:9, ohnebereich.')
        self.assertEqual(self.tags_of(self.crate), [])
        self.assertEqual(Tag.objects.count(), 1)
        # foreign addresses are not accepted as a return target
        response = self.bulk([self.crate], 'eva:40c3', next='https://evil.example.org/')
        self.assertEqual(response.redirect_chain, [(reverse('crates:list'), 302)])
        self.assertEqual(self.tags_of(self.crate), ['eva:40c3'])
        self.assertEqual(self.client.get(reverse('crates:bulk-tag')).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post(reverse('crates:bulk-tag'), {'c': ['0002'], 'tags': 'eva:40c3'}).status_code, 302)
        self.assertEqual(self.tags_of(self.other_crate), [])

    def test_packlist_for_a_filter_or_for_picked_crates(self):
        url = reverse('crates:packlist')
        self.bulk([self.crate, self.other_crate], 'eva:40c3')
        self.bulk([self.crate], 'transport:1')
        response = self.client.get(url, {'tag': 'eva:40c3'})
        self.assertEqual(response.context['crates'], [self.crate, self.other_crate])
        self.assertContains(response, '<h1>Packliste eva:40c3</h1>')
        self.assertContains(response, 'Kabelkiste')
        self.assertContains(response, 'href="/?tag=eva%3A40c3"')
        self.assertContains(response, 'href="?tag=eva%3A40c3&amp;format=csv"')
        self.assertEqual(self.client.get(url, {'tag': ['eva:40c3', 'transport:1']}).context['crates'], [self.crate])
        # checked crates from the print bar
        response = self.client.get(reverse('crates:print'), {'what': 'packlist', 'c': [self.other_crate.code], 'copies': '2'}, follow=True)
        self.assertEqual(response.context['crates'], [self.other_crate])
        self.assertContains(response, '<h1>Packliste</h1>')
        self.assertContains(self.client.get(reverse('crates:list'), {'tag': 'eva:40c3'}), f'href="{url}?tag=eva%3A40c3"')

    @override_settings(PUBLIC_BASE_URL='https://crates.c-base.org')
    def test_packlist_as_csv(self):
        self.bulk([self.crate, self.other_crate], 'eva:40c3 transport:1')
        self.crate.name, self.crate.needs_attention, self.crate.attention_note = '=SUMME(A1)', True, 'zu; voll'
        self.crate.save()
        response = self.client.get(reverse('crates:packlist'), {'tag': 'eva:40c3', 'format': 'csv'})
        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('filename="crates-eva-40c3.csv"', response['Content-Disposition'])
        text = response.content.decode('utf-8')
        self.assertTrue(text.startswith('\ufeffID;Bezeichnung;'))
        rows = list(csv.reader(io.StringIO(text.lstrip('\ufeff')), delimiter=';'))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1], [
            '0001', "'=SUMME(A1)", 'CUSTOM', 'alice', '', 'eva:40c3 transport:1',
            'ja', 'zu; voll', '1', 'https://crates.c-base.org/0001',
        ])
        self.assertEqual(rows[2][3:7], ['bob', '', 'eva:40c3 transport:1', ''])
        response = self.client.get(reverse('crates:print'), {'what': 'packlist-csv', 'c': ['0002']}, follow=True)
        self.assertIn('filename="crates-liste.csv"', response['Content-Disposition'])

    @override_settings(PUBLIC_BASE_URL='https://crates.c-base.org')
    def test_packlist_as_markdown(self):
        self.bulk([self.crate, self.other_crate], 'eva:40c3')
        self.crate.name, self.crate.crate_type = 'Kabel *2* [neu]', box(170)
        self.crate.needs_attention, self.crate.attention_note = True, 'Deckel fehlt\nund zu voll'
        self.crate.save()
        response = self.client.get(reverse('crates:packlist'), {'tag': 'eva:40c3', 'format': 'md'})
        self.assertEqual(response['Content-Type'], 'text/markdown; charset=utf-8')
        self.assertIn('filename="crates-eva-40c3.md"', response['Content-Disposition'])
        lines = response.content.decode('utf-8').splitlines()
        self.assertEqual(lines[0], '# Packliste eva:40c3')
        self.assertRegex(lines[2], r'^2 Crates · Stand \d\d\.\d\d\.\d{4}$')
        self.assertEqual(lines[4:], [
            '- [ ] **[0001](https://crates.c-base.org/0001)** Kabel \\*2\\* \\[neu\\] – EUROBOX 600x400x170 grau · alice · `eva:40c3`',
            '  - ⚠ Needs attention: Deckel fehlt und zu voll',
            '- [ ] **[0002](https://crates.c-base.org/0002)** Werkzeug – CUSTOM · bob · `eva:40c3`',
        ])
        self.assertContains(self.client.get(reverse('crates:packlist'), {'tag': 'eva:40c3'}), 'href="?tag=eva%3A40c3&amp;format=md"')
        response = self.client.get(reverse('crates:print'), {'what': 'packlist-md', 'c': ['0002']}, follow=True)
        self.assertIn('filename="crates-liste.md"', response['Content-Disposition'])

    def test_dev_null_belongs_to_unbecannt(self):
        self.assertEqual([str(member) for member in Crate.objects.get(code='0000').responsible.all()], ['unbecannt'])

    def test_needs_attention_is_set_in_the_form_shown_and_filterable(self):
        other = Crate.objects.create(name='Unauffällig')
        self.assertNotContains(self.client.get(self.crate.get_absolute_url()), 'class="attention"')
        data = {'name': self.crate.name, 'crate_type': self.crate.crate_type_id, 'needs_attention': 'on'}
        self.client.post(reverse('crates:update', args=[self.crate.code]), data)
        self.crate.refresh_from_db()
        self.assertTrue(self.crate.needs_attention)
        self.assertContains(self.client.get(self.crate.get_absolute_url()), 'class="attention"')
        response = self.client.get(reverse('crates:list'))
        self.assertContains(response, 'class="attention', count=1)
        self.assertIn(other, response.context['object_list'])
        response = self.client.get(reverse('crates:list'), {'attention': '1'})
        self.assertEqual(list(response.context['object_list']), [self.crate])
        # without the checkbox in the form the flag is gone again
        del data['needs_attention']
        self.client.post(reverse('crates:update', args=[self.crate.code]), data)
        self.crate.refresh_from_db()
        self.assertFalse(self.crate.needs_attention)

    def test_attention_note_says_what_the_problem_is_and_goes_away_with_the_flag(self):
        url = reverse('crates:update', args=[self.crate.code])
        data = {'name': self.crate.name, 'crate_type': self.crate.crate_type_id, 'attention_note': 'Deckel geht nicht mehr zu'}
        self.client.post(url, {**data, 'needs_attention': 'on'})
        self.crate.refresh_from_db()
        self.assertEqual(self.crate.attention_note, 'Deckel geht nicht mehr zu')
        self.assertContains(self.client.get(self.crate.get_absolute_url()), 'Deckel geht nicht mehr zu')
        self.assertContains(self.client.get(reverse('crates:list')), 'Deckel geht nicht mehr zu')
        # the search also finds the crate by its note
        response = self.client.get(reverse('crates:list'), {'q': 'deckel'})
        self.assertEqual(list(response.context['object_list']), [self.crate])
        # without the checkbox no note remains
        self.client.post(url, data)
        self.crate.refresh_from_db()
        self.assertEqual(self.crate.attention_note, '')
        self.assertNotContains(self.client.get(self.crate.get_absolute_url()), 'Deckel geht nicht mehr zu')

    def test_add_edit_and_remove_item(self):
        self.client.post(reverse('crates:item-create', args=[self.crate.code]), {'name': 'Netzteil', 'quantity': 2})
        item = self.crate.items.get(name='Netzteil')
        self.client.post(reverse('crates:item-update', args=[item.pk]), {'name': 'Netzteil', 'quantity': 3})
        item.refresh_from_db()
        self.assertEqual(item.quantity, 3)
        self.client.post(reverse('crates:item-delete', args=[item.pk]))
        self.assertFalse(self.crate.items.filter(name='Netzteil').exists())

    def test_only_managers_delete_crates(self):
        url = reverse('crates:delete', args=[self.other_crate.code])
        form = reverse('crates:update', args=[self.other_crate.code])
        # no link, no question, no deleting - not even for /dev/null's refusal
        self.assertNotContains(self.client.get(form), url)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.assertEqual(self.client.get(reverse('crates:delete', args=['0000'])).status_code, 403)
        self.assertTrue(Crate.objects.filter(pk=self.other_crate.pk).exists())
        self.make_manager()
        self.assertContains(self.client.get(form), url)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url)
        self.assertFalse(Crate.objects.filter(pk=self.other_crate.pk).exists())

    @override_settings(PUBLIC_BASE_URL='https://crates.example.org')
    def test_public_url_uses_configured_base(self):
        self.assertEqual(public_url(self.crate), f'https://crates.example.org/{self.crate.code}')
        self.assertContains(self.client.get(self.crate.get_absolute_url()), public_url(self.crate))

    @override_settings(PUBLIC_BASE_URL='https://crates.c-base.org')
    def test_detail_offers_the_qr_code_link_for_copying(self):
        response = self.client.get(self.crate.get_absolute_url())
        self.assertContains(response, f'id="copy-link" data-link="https://crates.c-base.org/{self.crate.code}"')

    @override_settings(PUBLIC_BASE_URL='https://crates.c-base.org')
    def test_only_managers_get_the_buttons_for_writing_and_locking_nfc_tags(self):
        from django.contrib.staticfiles import finders

        self.assertIsNotNone(finders.find('crates/nfc.js'))
        page = self.client.get(self.crate.get_absolute_url())
        for text in ('nfc-write', 'crates/nfc.js', 'NFC-Tag beschreiben'):
            self.assertNotContains(page, text)
        self.make_manager()
        page = self.client.get(self.crate.get_absolute_url())
        self.assertContains(page, f'id="nfc-write" data-url="https://crates.c-base.org/{self.crate.code}" data-lockable="1" hidden')
        self.assertContains(page, 'crates/nfc.js')
        # hidden until the script finds that the browser can write tags
        self.assertContains(page, 'id="nfc-lock-button" hidden')

    def test_tags_are_not_locked_onto_an_address_that_is_only_guessed(self):
        self.make_manager()
        self.assertContains(self.client.get(self.crate.get_absolute_url()), 'data-lockable="" hidden')

    def test_detail_offers_the_ql_print_file_of_the_list(self):
        response = self.client.get(self.crate.get_absolute_url())
        link = f'{reverse("crates:labels")}?c={self.crate.code}&amp;format=ql'
        self.assertContains(response, f'href="{link}"')
        download = self.client.get(link.replace('&amp;', '&'))
        self.assertIn(f'attachment; filename="crate-{self.crate.code}-ql700.bin"', download['Content-Disposition'])

    def test_label_is_landscape_png_in_tape_width(self):
        response = self.client.get(reverse('crates:label', args=[self.crate.code]))
        self.assertEqual(response['Content-Type'], 'image/png')
        image = Image.open(io.BytesIO(response.content))
        self.assertEqual(image.width, 696)
        self.assertLess(image.height, image.width)
        self.assertEqual(image.mode, '1')

    def test_label_pdf_is_one_page_in_tape_width(self):
        response = self.client.get(reverse('crates:label-pdf', args=[self.crate.code]), {'download': '1'})
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('crate-0001.pdf', response['Content-Disposition'])
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertEqual(response.content.count(b'/Type /Page\n'), 1)
        # 62 mm = 175.7 pt wide; 33 mm = 93.6 pt long: label (26.5 mm) plus a good
        # 3 mm margin at top and bottom that the printer cannot print on
        self.assertRegex(response.content, rb'/MediaBox \[ 0 0 175\.\d+ 93\.\d+ \]')

    def test_label_does_not_depend_on_changeable_crate_data(self):
        before = self.client.get(reverse('crates:label', args=[self.crate.code])).content
        self.crate.name = 'Umbenannt'
        self.crate.save()
        Item.objects.create(crate=self.crate, name='Neu')
        self.assertEqual(before, self.client.get(reverse('crates:label', args=[self.crate.code])).content)

    def test_label_fits_narrow_tape(self):
        image = render_label('https://crates.example.org/001A', '001A', tape_px=306)
        self.assertEqual(image.width, 306)

    def test_label_length_is_the_same_for_every_number(self):
        sizes = {render_label(f'https://crates.example.org/{code}', code).size for code in ['0000', '1111', 'FFFF', '8B3D']}
        self.assertEqual(len(sizes), 1)

    def test_every_label_font_fits_the_tape_with_margins(self):
        for font in FONTS:
            with self.subTest(font=font):
                image = render_label('https://crates.example.org/0000', '0000', font=font)
                left, top, right, bottom = ImageOps.invert(image.convert('L')).getbbox()
                self.assertEqual(image.width, 696)
                self.assertGreater(top, 5)
                self.assertGreater(left, 5)
                # Fonts round to whole pixels, hence two pixels of slack.
                self.assertLessEqual(bottom, image.height - top + 2)
                self.assertLess(right, image.width - 5)

    def test_font_can_be_chosen_per_request(self):
        url = reverse('crates:label', args=[self.crate.code])
        default = self.client.get(url).content
        self.assertNotEqual(default, self.client.get(url, {'font': 'orbitron'}).content)
        self.assertEqual(default, self.client.get(url, {'font': 'gibtsnicht'}).content)

    def test_nfc_logo_sits_below_the_qr_code_and_can_be_switched_off(self):
        url = 'https://crates.c-base.org/10F0'
        with_logo = render_label(url, '10F0')
        without = render_label(url, '10F0', nfc=False)
        self.assertEqual(with_logo.width, without.width)
        # Bottom left, below the QR code, there is something with the logo and nothing without …
        def ink(image, box):
            return sum(ImageOps.invert(image.convert('L')).crop(box).tobytes())
        lower_left = lambda image: (0, int(image.height * 0.78), int(image.width * 0.33), image.height)
        self.assertGreater(ink(with_logo, lower_left(with_logo)), 0)
        with override_settings(LABEL_NFC_LOGO=False):
            self.assertEqual(render_label(url, '10F0').tobytes(), without.tobytes())
        # The print cards carry no tag: they ask for the label without the logo.
        self.client.force_login(get_user_model().objects.create_user('nfc-tester'))
        crate = Crate.objects.create(name='Ohne Tag')
        label_url = reverse('crates:label', args=[crate.code])
        plain = Image.open(io.BytesIO(self.client.get(label_url, {'nfc': '0'}).content))
        expected = render_label(f'http://testserver/{crate.code}', crate.code, nfc=False)
        self.assertEqual(plain.convert('1').tobytes(), expected.convert('1').tobytes())
        self.assertNotEqual(self.client.get(label_url).content, self.client.get(label_url, {'nfc': '0'}).content)
        self.assertContains(self.client.get(reverse('crates:card', args=[crate.code])), f'{label_url}?nfc=0"')
        # … and the logo is as wide as the QR code.
        logo = nfc_logo(200)
        self.assertEqual(logo.width, 200)
        self.assertLess(logo.height, 80)

    def test_default_label_sets_the_number_in_orbitron(self):
        from .labels import _Typeface
        face = _Typeface('baijamjuree')
        self.assertEqual(face.spec['file'], 'BaiJamjuree-Bold.ttf')
        self.assertEqual(face.code_face.spec['file'], 'Orbitron.ttf')
        self.assertIs(_Typeface('orbitron').code_face.spec, _Typeface('orbitron').spec)


class CrateTypeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member = get_user_model().objects.create_user('alice', password='pw')
        cls.member.groups.add(Group.objects.get(name='Manager'))

    def setUp(self):
        self.client.force_login(self.member)

    def test_type_reads_as_name_dimensions_and_colour(self):
        self.assertEqual(str(box(170)), 'EUROBOX 600x400x170 grau')
        self.assertEqual(str(CrateType.custom()), 'CUSTOM')
        self.assertEqual(str(CrateType(name='POSTBOX', length_mm=500, width_mm=300, color='gelb')), 'POSTBOX 500x300 gelb')

    def test_the_types_of_c_base_and_custom_exist_from_the_start(self):
        self.assertEqual(
            [str(kind) for kind in CrateType.objects.all()],
            ['CUSTOM', 'EUROBOX 600x400x170 grau', 'EUROBOX 600x400x320 grau', 'EUROBOX 640x400x420 grau'],
        )

    def test_crate_without_type_becomes_custom(self):
        crate = Crate.objects.create(name='Sonderling')
        self.assertEqual(crate.crate_type, CrateType.custom())
        self.assertEqual(CrateType.objects.filter(name='CUSTOM').count(), 1)

    def test_form_offers_the_types_and_requires_one(self):
        page = self.client.get(reverse('crates:create'))
        self.assertContains(page, 'EUROBOX 640x400x420 grau</option>')
        self.assertContains(page, 'CUSTOM</option>')
        self.assertNotContains(page, 'name="height_mm"')
        response = self.client.post(reverse('crates:create'), {'name': 'Ohne Typ'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Crate.objects.filter(name='Ohne Typ').exists())

    def test_type_is_shown_on_crate_card_and_packlist(self):
        crate = Crate.objects.create(name='Kabel', crate_type=box(170))
        for url in (crate.get_absolute_url(), reverse('crates:card', args=[crate.code]), reverse('crates:packlist')):
            self.assertContains(self.client.get(url), 'EUROBOX 600x400x170 grau')

    def test_type_in_use_cannot_be_deleted(self):
        from django.db.models import ProtectedError
        Crate.objects.create(name='Kabel', crate_type=box(170))
        with self.assertRaises(ProtectedError):
            box(170).delete()


def photo_upload(size=(3000, 2000), name='IMG_0001.jpg', orientation=None):
    image = Image.new('RGB', size, (200, 30, 30))
    exif = Image.Exif()
    exif[0x010F] = 'Geheime Kamera'
    if orientation:
        exif[0x0112] = orientation
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', exif=exif)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type='image/jpeg')


@override_settings(PRINT_COPIES=1)
class PhotoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member = get_user_model().objects.create_user('alice', password='pw')
        cls.crate = Crate.objects.create(name='Kabelkiste')

    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.media = Path(media.name)
        settings = override_settings(MEDIA_ROOT=self.media)
        settings.enable()
        self.addCleanup(settings.disable)
        self.client.force_login(self.member)
        self.upload_url = reverse('crates:photo-upload', args=[self.crate.code])

    def files(self):
        return [path for path in self.media.rglob('*') if path.is_file()]

    def test_upload_stores_a_shrunk_photo_and_shows_it_on_the_crate(self):
        response = self.client.post(self.upload_url, {'images': photo_upload()})
        self.assertRedirects(response, f'/{self.crate.code}#fotos', fetch_redirect_response=False)
        photo = self.crate.photos.get()
        self.assertEqual(photo.uploaded_by, self.member)
        with Image.open(photo.image.path) as image:
            self.assertEqual(image.size, (1600, 1067))
        with Image.open(photo.thumbnail.path) as image:
            self.assertEqual(max(image.size), 400)
        page = self.client.get(self.crate.get_absolute_url())
        self.assertContains(page, reverse('crates:photo-thumbnail', args=[self.crate.code, photo.pk]))
        self.assertContains(page, reverse('crates:photo', args=[self.crate.code, photo.pk]))

    def test_several_photos_in_one_upload(self):
        self.client.post(self.upload_url, {'images': [photo_upload(name='a.jpg'), photo_upload(name='b.jpg')]})
        self.assertEqual(self.crate.photos.count(), 2)

    def test_metadata_is_removed_and_the_file_name_is_not_kept(self):
        self.client.post(self.upload_url, {'images': photo_upload(name='Mein Wohnzimmer.jpg')})
        photo = self.crate.photos.get()
        self.assertNotIn('Wohnzimmer', photo.image.name)
        with Image.open(photo.image.path) as image:
            self.assertEqual(len(image.getexif()), 0)

    def test_photo_taken_upright_is_stored_upright(self):
        # Orientation 6: the phone stores landscape and records the rotation only in EXIF.
        self.client.post(self.upload_url, {'images': photo_upload(size=(800, 600), orientation=6)})
        with Image.open(self.crate.photos.get().image.path) as image:
            self.assertEqual(image.size, (600, 800))

    def test_png_with_transparency_becomes_jpeg(self):
        buffer = io.BytesIO()
        Image.new('RGBA', (100, 100), (0, 0, 0, 0)).save(buffer, format='PNG')
        self.client.post(self.upload_url, {'images': SimpleUploadedFile('a.png', buffer.getvalue())})
        with Image.open(self.crate.photos.get().image.path) as image:
            self.assertEqual(image.format, 'JPEG')
            self.assertEqual(image.getpixel((50, 50)), (255, 255, 255))

    def test_file_that_is_no_image_is_rejected_with_a_message(self):
        upload = SimpleUploadedFile('notizen.jpg', b'kein bild')
        response = self.client.post(self.upload_url, {'images': upload}, follow=True)
        self.assertContains(response, 'notizen.jpg')
        self.assertFalse(Photo.objects.exists())
        self.assertEqual(self.files(), [])

    def test_upload_without_file_shows_a_message(self):
        response = self.client.post(self.upload_url, follow=True)
        self.assertContains(response, 'kein Bild ausgewählt')

    def test_card_tile_is_landscape_and_turns_an_upright_photo(self):
        self.client.post(self.upload_url, {'images': [photo_upload(size=(1600, 900)), photo_upload(size=(600, 1600))]})
        for photo in self.crate.photos.all():
            response = self.client.get(reverse('crates:photo-card', args=[self.crate.code, photo.pk]))
            self.assertEqual(response['Content-Type'], 'image/jpeg')
            with Image.open(io.BytesIO(response.content)) as image:
                self.assertEqual(image.size, (1200, 900))
        self.assertContains(
            self.client.get(reverse('crates:card', args=[self.crate.code])),
            reverse('crates:photo-card', args=[self.crate.code, photo.pk]),
        )
        self.client.logout()
        response = self.client.get(reverse('crates:photo-card', args=[self.crate.code, photo.pk]))
        self.assertEqual(response.status_code, 302)

    def test_photos_are_only_served_to_logged_in_members(self):
        self.client.post(self.upload_url, {'images': photo_upload()})
        photo = self.crate.photos.get()
        for name in ('crates:photo', 'crates:photo-thumbnail'):
            response = self.client.get(reverse(name, args=[self.crate.code, photo.pk]))
            self.assertEqual(response['Content-Type'], 'image/jpeg')
            Image.open(io.BytesIO(b''.join(response.streaming_content))).verify()
        self.client.logout()
        response = self.client.get(reverse('crates:photo', args=[self.crate.code, photo.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login/', response['Location'])
        self.assertEqual(self.client.post(self.upload_url, {'images': photo_upload()}).status_code, 302)
        self.assertEqual(self.crate.photos.count(), 1)

    def age_files(self):
        """Makes the stored files two hours old; clearing up leaves younger ones alone."""
        two_hours_ago = time.time() - 2 * 3600
        for path in self.files():
            os.utime(path, (two_hours_ago, two_hours_ago))

    def test_deleted_photo_keeps_its_files_until_no_recorded_state_shows_it(self):
        self.client.post(self.upload_url, {'images': photo_upload()})
        self.assertEqual(len(self.files()), 2)
        response = self.client.post(reverse('crates:photo-delete', args=[self.crate.code, self.crate.photos.get().pk]))
        self.assertRedirects(response, f'/{self.crate.code}#fotos', fetch_redirect_response=False)
        self.assertFalse(Photo.objects.exists())
        # the history still shows the photo, so clearing up leaves the files alone
        self.age_files()
        call_command('purge_photo_files', stdout=io.StringIO())
        self.assertEqual(len(self.files()), 2)
        Revision.objects.all().delete()
        self.client.post(self.upload_url, {'images': photo_upload()})
        Photo.objects.all().delete()
        Revision.objects.all().delete()
        # files as young as these could belong to an upload that is still running
        output = io.StringIO()
        call_command('purge_photo_files', '--dry-run', stdout=output)
        self.assertIn('2 Dateien würden gelöscht', output.getvalue())
        self.assertEqual(len(self.files()), 4)
        # only the old pair goes; the young one may be kept by an upload in progress
        call_command('purge_photo_files', stdout=io.StringIO())
        self.assertEqual(len(self.files()), 2)
        self.age_files()
        call_command('purge_photo_files', stdout=io.StringIO())
        self.assertEqual(self.files(), [])

    def test_emptying_takes_out_items_photos_and_tags_and_sets_status_empty(self):
        crate = self.crate
        location = Location.objects.create(name='Lager')
        Crate.objects.filter(pk=crate.pk).update(location=location, description='bunt gemischt')
        crate.responsible.add(self.member)
        Item.objects.create(crate=crate, name='HDMI-Kabel', quantity=4)
        crate.tags.add(Tag.objects.create(scope='eva', value='40c3'), Tag.objects.create(scope='status', value='verladen'))
        self.client.post(self.upload_url, {'images': photo_upload()})
        url = reverse('crates:empty', args=[crate.code])
        page = self.client.get(crate.get_absolute_url())
        self.assertContains(page, f'action="{url}"')
        self.assertEqual(self.client.get(url).status_code, 405)

        response = self.client.post(url, follow=True)
        self.assertRedirects(response, crate.get_absolute_url())
        self.assertContains(response, f'{crate.code} ist geleert.')
        crate.refresh_from_db()
        self.assertFalse(crate.has_contents)
        self.assertEqual([str(tag) for tag in crate.tags.all()], ['status:empty'])
        # the box itself stays as it is
        self.assertEqual((crate.name, crate.description, crate.location), ('Kabelkiste', 'bunt gemischt', location))
        self.assertEqual(list(crate.responsible.all()), [self.member])
        # the files stay for the history, which leads back to the state before
        self.assertEqual(len(self.files()), 2)
        newest, before = revisions_of(crate)[:2]
        self.assertEqual(newest.comment, 'Geleert: Inhalt, Fotos und Tags entfernt, status:empty gesetzt')
        self.assertEqual(newest.user, self.member)
        self.client.post(reverse('crates:revision', args=[crate.code, before.pk]))
        self.assertEqual(crate.items.count(), 1)
        self.assertEqual(crate.photos.count(), 1)
        self.assertEqual([str(tag) for tag in crate.tags.all()], ['eva:40c3', 'status:verladen'])

        # an empty crate is left alone: no entry in the history
        self.client.post(url)
        count = revisions_of(crate).count()
        self.assertContains(self.client.post(url, follow=True), f'{crate.code} war schon leer.')
        self.assertEqual(revisions_of(crate).count(), count)

    def test_dev_null_is_not_emptied(self):
        bin = Crate.objects.get(code='0000')
        Item.objects.create(crate=bin, name='Schrott')
        self.assertNotContains(self.client.get(bin.get_absolute_url()), reverse('crates:empty', args=['0000']))
        response = self.client.post(reverse('crates:empty', args=['0000']), follow=True)
        self.assertContains(response, 'lässt sich nicht leeren')
        self.assertEqual(bin.items.count(), 1)
        self.assertFalse(bin.tags.exists())

    def test_clearing_up_keeps_the_files_of_photos_that_are_on_a_crate(self):
        self.client.post(self.upload_url, {'images': photo_upload()})
        Revision.objects.all().delete()
        self.age_files()
        call_command('purge_photo_files', stdout=io.StringIO())
        self.assertEqual(len(self.files()), 2)

    def test_missing_file_is_404(self):
        self.client.post(self.upload_url, {'images': photo_upload()})
        photo = self.crate.photos.get()
        Path(photo.image.path).unlink()
        self.assertEqual(self.client.get(reverse('crates:photo', args=[self.crate.code, photo.pk])).status_code, 404)

    def test_unknown_crate_is_404(self):
        self.assertEqual(self.client.post('/0FFF/pics/', {'images': photo_upload()}).status_code, 404)

    def test_card_shows_details_content_and_at_most_four_photos(self):
        Item.objects.create(crate=self.crate, name='HDMI-Kabel', quantity=4)
        for _ in range(5):
            self.client.post(self.upload_url, {'images': photo_upload(size=(200, 100))})
        response = self.client.get(reverse('crates:card', args=[self.crate.code]))
        self.assertContains(response, 'Kabelkiste')
        self.assertContains(response, 'HDMI-Kabel')
        self.assertContains(response, reverse('crates:label', args=[self.crate.code]))
        self.assertContains(response, '<body class="a5">')
        self.assertEqual(len(response.context['cards'][0]['photos']), 4)
        newest = self.crate.photos.first()
        self.assertContains(response, reverse('crates:photo-card', args=[self.crate.code, newest.pk]))

    def test_card_format_can_be_chosen_and_falls_back_to_a5(self):
        url = reverse('crates:card', args=[self.crate.code])
        self.assertContains(self.client.get(url, {'format': 'a6'}), '<body class="a6">')
        self.assertContains(self.client.get(url, {'format': 'a0'}), '<body class="a5">')

    def test_card_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse('crates:card', args=[self.crate.code])).status_code, 302)

    def test_a5_prints_on_portrait_a4_and_a6_on_landscape(self):
        url = reverse('crates:card', args=[self.crate.code])
        self.assertContains(self.client.get(url), 'size: A4 portrait')
        self.assertContains(self.client.get(url, {'format': 'a6'}), 'size: A4 landscape')

    def test_low_crates_get_shorter_a6_cards(self):
        self.crate.crate_type = box(170)
        self.crate.save()
        high = Crate.objects.create(name='Hoch', crate_type=box(320))
        url = reverse('crates:cards')
        query = {'c': [self.crate.code, high.code], 'format': 'a6-170'}
        response = self.client.get(url, {**query, 'copies': '2'})
        self.assertEqual([card['short'] for card in response.context['cards']], [True, True, False, False])
        self.assertContains(response, '<body class="a6">')
        self.assertContains(response, 'size: A4 landscape')
        self.assertContains(response, 'no-photos short"', count=2)
        # plain A6 has no short cards
        plain = self.client.get(url, {**query, 'copies': '2', 'format': 'a6'})
        self.assertEqual(plain.context['short_count'], 0)

    def test_crate_page_offers_the_short_card_only_for_low_crates(self):
        for height, offered in ((170, True), (None, True), (320, False)):
            self.crate.crate_type = box(height)
            self.crate.save()
            page = self.client.get(self.crate.get_absolute_url())
            (self.assertContains if offered else self.assertNotContains)(page, '?format=a6-170"')

    def test_several_crates_share_sheets_two_per_a5_and_four_per_a6(self):
        codes = [self.crate.code] + [Crate.objects.create(name=f'Kiste {n}').code for n in range(4)]
        url = reverse('crates:cards')
        a5 = self.client.get(url, {'c': codes, 'format': 'a5'})
        self.assertEqual([len(sheet) for sheet in a5.context['sheets']], [2, 2, 1])
        a6 = self.client.get(url, {'c': codes, 'format': 'a6'})
        self.assertEqual([len(sheet) for sheet in a6.context['sheets']], [4, 1])
        self.assertContains(a6, 'Kiste 3')
        self.assertContains(a6, 'class="sheet"', count=2)
        # the switch keeps the selection
        self.assertContains(a6, f'c={codes[0]}&amp;c={codes[1]}')

    def test_card_sheet_ignores_unknown_codes_and_needs_a_selection(self):
        url = reverse('crates:cards')
        response = self.client.get(url, {'c': [self.crate.code.lower(), 'FFFE', 'unsinn']})
        self.assertEqual(len(response.context['cards']), 1)
        response = self.client.get(url, follow=True)
        self.assertRedirects(response, reverse('crates:list'))
        self.assertContains(response, 'mindestens eine Crate')

    def test_list_offers_selection_for_card_printing(self):
        response = self.client.get(reverse('crates:list'))
        self.assertContains(response, f'name="c" value="{self.crate.code}"')
        self.assertContains(response, f'action="{reverse("crates:print")}"')
        self.assertContains(response, '<option value="cards-a6">')
        self.assertContains(response, '<option value="cards-a6-170">')

    def make_two_packed_crates(self):
        """self.crate with cables and a photo, and a second crate with dust and a photo."""
        self.bob = get_user_model().objects.create_user('bob', password='pw')
        self.tag, self.old_tag = Tag.objects.create(scope='eva', value='40c3'), Tag.objects.create(scope='transport', value='1')
        self.crate.description, self.crate.crate_type = 'Alles mit Stecker', box(170, 'blau')
        self.crate.needs_attention, self.crate.attention_note = True, 'Deckel fehlt'
        self.crate.save()
        self.crate.responsible.set([self.member, self.bob])
        self.crate.tags.add(self.tag)
        Item.objects.create(crate=self.crate, name='HDMI-Kabel', quantity=4)
        self.client.post(self.upload_url, {'images': photo_upload(size=(200, 100))})
        target = Crate.objects.create(name='Altlast', description='weg damit', crate_type=box(320, 'rot'))
        target.responsible.add(self.bob)
        target.tags.add(self.old_tag)
        Item.objects.create(crate=target, name='Staub', quantity=1)
        self.client.post(reverse('crates:photo-upload', args=[target.code]), {'images': photo_upload(size=(200, 100))})
        return target

    def test_moving_swaps_the_contents_of_two_crates_and_loses_nothing(self):
        target = self.make_two_packed_crates()
        photo, old_photo = self.crate.photos.get(), target.photos.get()
        url = reverse('crates:move', args=[self.crate.code])

        # the preview shows both sides and changes nothing
        preview = self.client.get(url, {'to': target.code.lower()})
        for text in ('HDMI-Kabel', 'Staub', 'Altlast', 'weg damit', 'es geht nichts verloren', f'Inhalt von {self.crate.code} und {target.code} tauschen',
                     reverse('crates:photo-thumbnail', args=[target.code, old_photo.pk])):
            self.assertContains(preview, text)
        self.assertEqual(target.items.get().name, 'Staub')

        response = self.client.post(url, {'to': target.code})
        self.assertRedirects(response, target.get_absolute_url(), fetch_redirect_response=False)
        target.refresh_from_db()
        self.assertEqual((target.name, target.description), ('Kabelkiste', 'Alles mit Stecker'))
        self.assertEqual((target.needs_attention, target.attention_note), (True, 'Deckel fehlt'))
        self.assertCountEqual(target.responsible.all(), [self.member, self.bob])
        self.assertEqual(list(target.tags.all()), [self.tag])
        self.assertEqual([str(item) for item in target.items.all()], ['4 × HDMI-Kabel'])
        self.assertEqual(list(target.photos.all()), [photo])
        self.assertEqual(self.client.get(reverse('crates:photo', args=[target.code, photo.pk])).status_code, 200)
        # the box itself keeps what belongs to it
        self.assertEqual(str(target.crate_type), 'EUROBOX 600x400x320 rot')

        # what the target held is now in the crate the contents came from
        self.crate.refresh_from_db()
        self.assertEqual((self.crate.name, self.crate.description, str(self.crate.crate_type)), ('Altlast', 'weg damit', 'EUROBOX 600x400x170 blau'))
        self.assertFalse(self.crate.needs_attention)
        self.assertEqual(list(self.crate.responsible.all()), [self.bob])
        self.assertEqual(list(self.crate.tags.all()), [self.old_tag])
        self.assertEqual([str(item) for item in self.crate.items.all()], ['1 × Staub'])
        self.assertEqual(list(self.crate.photos.all()), [old_photo])
        self.assertEqual(len(self.files()), 4)

        # the same move the other way round undoes it
        self.client.post(reverse('crates:move', args=[target.code]), {'to': self.crate.code})
        self.crate.refresh_from_db()
        self.assertEqual((self.crate.name, self.crate.attention_note), ('Kabelkiste', 'Deckel fehlt'))
        self.assertEqual(list(self.crate.photos.all()), [photo])
        self.assertEqual(target.items.get().name, 'Staub')

    def test_moving_into_a_crate_without_contents_is_offered_as_a_plain_move(self):
        target = Crate.objects.create(name='leer')
        page = self.client.get(reverse('crates:move', args=[self.crate.code]), {'to': target.code})
        self.assertContains(page, f'Nach {target.code} umziehen')
        self.assertNotContains(page, 'tauschen</button>')

    def test_moving_needs_another_existing_crate_that_is_not_dev_null(self):
        Item.objects.create(crate=self.crate, name='HDMI-Kabel', quantity=4)
        url = reverse('crates:move', args=[self.crate.code])
        self.assertContains(self.client.get(self.crate.get_absolute_url()), f'href="{url}"')
        self.assertNotContains(self.client.get('/0000'), reverse('crates:move', args=['0000']))
        for to, message in ((self.crate.code, 'dieselbe Crate'), ('0FFF', 'gibt es nicht'), ('0000', '/dev/null'), ('xyz', 'keine Crate-ID')):
            self.assertContains(self.client.get(url, {'to': to}), message)
            self.assertContains(self.client.post(url, {'to': to}), message)
        self.assertEqual(self.client.post(reverse('crates:move', args=['0000']), {'to': self.crate.code}).status_code, 200)
        self.crate.refresh_from_db()
        self.assertEqual((self.crate.name, self.crate.items.count()), ('Kabelkiste', 1))
        self.assertEqual(Crate.objects.get(code='0000').name, '/dev/null')
        self.assertFalse(Revision.objects.exists())
        self.client.logout()
        self.assertEqual(self.client.post(url, {'to': '0000'}).status_code, 302)

    def test_failed_move_leaves_both_crates_as_they_were(self):
        target = self.make_two_packed_crates()
        with mock.patch.object(Crate.tags.related_manager_cls, 'set', side_effect=RuntimeError('kaputt')):
            with self.assertRaises(RuntimeError):
                self.crate.swap_contents_with(target)
        self.crate.refresh_from_db()
        self.assertEqual((self.crate.name, self.crate.items.get().name, self.crate.photos.count()), ('Kabelkiste', 'HDMI-Kabel', 1))
        self.assertEqual((Crate.objects.get(pk=target.pk).name, target.items.get().name), ('Altlast', 'Staub'))

    def history(self, crate):
        """The history page of a crate as (member, note) per row, newest first."""
        page = self.client.get(reverse('crates:history', args=[crate.code]))
        return [(str(revision.user or ''), revision.comment) for revision in page.context['revisions']]

    def test_every_change_is_recorded_with_the_member_who_made_it(self):
        code = self.crate.code
        self.assertContains(self.client.get(self.crate.get_absolute_url()), f'href="{reverse("crates:history", args=[code])}"')
        self.assertContains(self.client.get(reverse('crates:history', args=[code])), 'Noch nichts aufgezeichnet')
        tag = Tag.objects.create(scope='eva', value='40c3')
        form = {'name': 'Kabel', 'crate_type': box().pk, 'responsible': [self.member.pk]}
        self.client.post(reverse('crates:update', args=[code]), form)
        # saving the form again without a change is no new entry
        self.client.post(reverse('crates:update', args=[code]), form)
        self.client.post(reverse('crates:item-create', args=[code]), {'name': 'Netzteil', 'quantity': 2})
        item = self.crate.items.get()
        bob = get_user_model().objects.create_user('bob', password='pw')
        self.client.force_login(bob)
        self.client.post(reverse('crates:item-update', args=[item.pk]), {'name': 'Netzteil', 'quantity': 3})
        self.client.post(reverse('crates:item-delete', args=[item.pk]))
        self.client.post(self.upload_url, {'images': photo_upload(size=(200, 100))})
        # an upload that fails changes nothing and is no entry
        self.client.post(self.upload_url, {'images': SimpleUploadedFile('notizen.jpg', b'kein bild')})
        self.client.post(reverse('crates:photo-delete', args=[code, self.crate.photos.get().pk]))
        self.client.post(reverse('crates:bulk-tag'), {'c': [code], 'tags': str(tag), 'action': 'add'})
        self.assertEqual(self.history(self.crate), [
            ('bob', 'Tags gesetzt: eva:40c3'),
            ('bob', 'Foto gelöscht'),
            ('bob', 'Foto hinzugefügt'),
            ('bob', 'Position entfernt: 3 × Netzteil'),
            ('bob', 'Position geändert: 3 × Netzteil'),
            ('alice', 'Position hinzugefügt: 2 × Netzteil'),
            ('alice', 'Angaben bearbeitet'),
            # what the crate looked like before the first recorded change
            ('', 'Ausgangsstand'),
        ])
        page = self.client.get(reverse('crates:history', args=[code]))
        for text in ('bob', 'alice', 'Foto gelöscht', 'aktueller Stand'):
            self.assertContains(page, text)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('crates:history', args=[code])).status_code, 302)

    def test_new_crates_start_their_history_with_the_member_who_created_them(self):
        self.member.groups.add(Group.objects.get(name='Manager'))
        self.client.post(reverse('crates:create'), {'name': 'Neu', 'crate_type': box().pk})
        self.assertEqual(self.history(Crate.objects.get(name='Neu')), [('alice', 'Crate angelegt')])

    def test_an_older_state_is_shown_next_to_the_present_one_and_can_be_restored(self):
        target = self.make_two_packed_crates()
        code, photo = self.crate.code, self.crate.photos.get()
        # the state to return to: recorded by the last change, the upload of the photo
        packed = Revision.objects.filter(comment='Foto hinzugefügt').order_by('pk').first()
        self.client.post(reverse('crates:update', args=[code]), {'name': 'Murks', 'crate_type': box(420, 'grün').pk})
        self.client.post(reverse('crates:item-delete', args=[self.crate.items.get().pk]))
        self.client.post(reverse('crates:item-create', args=[code]), {'name': 'Falsch', 'quantity': 9})
        self.client.post(reverse('crates:photo-delete', args=[code, photo.pk]))
        url = reverse('crates:revision', args=[code, packed.pk])

        page = self.client.get(url)
        for text in ('Kabelkiste', 'HDMI-Kabel', 'Deckel fehlt', 'eva:', 'blau', 'Murks', 'Falsch', 'grün', 'Diesen Stand wiederherstellen'):
            self.assertContains(page, text)
        # the deleted photo is still shown as that state had it
        thumbnail = reverse('crates:revision-photo-thumbnail', args=[code, packed.pk, photo.pk])
        self.assertContains(page, thumbnail)
        for address in (thumbnail, reverse('crates:revision-photo', args=[code, packed.pk, photo.pk])):
            response = self.client.get(address)
            self.assertEqual(response['Content-Type'], 'image/jpeg')
            Image.open(io.BytesIO(b''.join(response.streaming_content))).verify()
        # a state of one crate is not reachable under another crate
        self.assertEqual(self.client.get(reverse('crates:revision', args=[target.code, packed.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('crates:revision-photo', args=[target.code, packed.pk, photo.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('crates:revision-photo', args=[code, packed.pk, target.photos.get().pk])).status_code, 404)

        self.client.force_login(self.bob)
        self.assertRedirects(self.client.post(url), f'/{code}', fetch_redirect_response=False)
        self.crate.refresh_from_db()
        self.assertEqual((self.crate.name, self.crate.description, str(self.crate.crate_type)), ('Kabelkiste', 'Alles mit Stecker', 'EUROBOX 600x400x170 blau'))
        self.assertEqual((self.crate.needs_attention, self.crate.attention_note), (True, 'Deckel fehlt'))
        self.assertCountEqual(self.crate.responsible.all(), [self.member, self.bob])
        self.assertEqual(list(self.crate.tags.all()), [self.tag])
        self.assertEqual([str(item) for item in self.crate.items.all()], ['4 × HDMI-Kabel'])
        restored = self.crate.photos.get()
        self.assertEqual((restored.image.name, restored.uploaded_by), (photo.image.name, self.member))
        # the history keeps the time to the millisecond
        self.assertLess(abs(restored.created_at - photo.created_at), timedelta(milliseconds=1))
        self.assertEqual(self.client.get(reverse('crates:photo', args=[code, restored.pk])).status_code, 200)
        # restoring is itself an entry, made by whoever did it; the other crate is untouched
        self.assertEqual(self.history(self.crate)[0][0], 'bob')
        self.assertIn('wiederhergestellt', self.history(self.crate)[0][1])
        self.assertEqual((Crate.objects.get(pk=target.pk).name, target.items.get().name), ('Altlast', 'Staub'))
        # and the state before restoring can be brought back just the same
        murks = Revision.objects.filter(comment='Foto gelöscht').get()
        self.client.post(reverse('crates:revision', args=[code, murks.pk]))
        self.crate.refresh_from_db()
        self.assertEqual((self.crate.name, self.crate.items.get().name, self.crate.photos.count()), ('Murks', 'Falsch', 0))
        self.assertEqual([member.username for member in self.crate.responsible.all()], ['unbecannt'])

    def test_a_move_is_one_entry_in_both_histories_and_restoring_touches_only_one_crate(self):
        target = self.make_two_packed_crates()
        before = revisions_of(self.crate).first()
        self.client.post(reverse('crates:move', args=[self.crate.code]), {'to': target.code})
        note = f'Inhalt getauscht: {self.crate.code} ⇄ {target.code}'
        self.assertEqual(self.history(self.crate)[0], ('alice', note))
        self.assertEqual(self.history(target)[0], ('alice', note))
        self.assertEqual(revisions_of(self.crate).first(), revisions_of(target).first())
        self.client.post(reverse('crates:revision', args=[self.crate.code, before.pk]))
        self.assertEqual(self.crate.items.get().name, 'HDMI-Kabel')
        self.assertEqual(self.crate.photos.count(), 1)
        # the target keeps what the move brought it, photo included
        self.assertEqual(target.items.get().name, 'HDMI-Kabel')
        self.assertEqual(target.photos.count(), 1)
        self.assertEqual(self.client.get(reverse('crates:photo', args=[target.code, target.photos.get().pk])).status_code, 200)

    def test_photo_address_and_file_name_carry_the_crate_id(self):
        self.client.post(self.upload_url, {'images': photo_upload(size=(200, 100))})
        photo = self.crate.photos.get()
        response = self.client.get(f'/{self.crate.code}/pic/{photo.pk}.jpg')
        self.assertEqual(response['Content-Disposition'], f'inline; filename="{self.crate.code}-{photo.pk}.jpg"')

    def test_photo_under_the_wrong_crate_is_404_and_cannot_be_deleted_there(self):
        self.client.post(self.upload_url, {'images': photo_upload(size=(200, 100))})
        photo = self.crate.photos.get()
        other = Crate.objects.create(name='Andere')
        self.assertEqual(self.client.get(reverse('crates:photo', args=[other.code, photo.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('crates:photo-delete', args=[other.code, photo.pk])).status_code, 404)
        self.assertTrue(Photo.objects.filter(pk=photo.pk).exists())

    def test_new_pictures_and_cards_have_english_paths(self):
        self.assertEqual(reverse('crates:create'), '/new/')
        self.assertEqual(reverse('crates:cards'), '/cards/')
        self.assertEqual(reverse('crates:photo', args=['10F0', 7]), '/10F0/pic/7.jpg')
        self.assertEqual(reverse('crates:photo-thumbnail', args=['10F0', 7]), '/10F0/pic/7-thumb.jpg')


class AddressTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('alice'))
        self.crate = Crate.objects.create(name='Kabelkiste', code='10F0')

    def test_crate_lives_directly_under_the_host_without_trailing_slash(self):
        self.assertEqual(self.crate.get_absolute_url(), '/10F0')
        self.assertContains(self.client.get('/10F0'), 'Kabelkiste')

    def test_old_prefix_and_trailing_slash_redirect_to_the_short_address(self):
        for old in ('/c/10F0/', '/10F0/'):
            self.assertRedirects(self.client.get(old), '/10F0', status_code=301)

    def test_hex_looking_words_do_not_shadow_fixed_pages(self):
        for name in ('crates:create', 'crates:cards'):
            self.assertNotEqual(self.client.get(reverse(name), {'c': '10F0'}).status_code, 404)
        # a word made of hex characters, however, is a crate ID
        self.assertEqual(self.client.get('/cafe').status_code, 404)
        Crate.objects.create(name='Kaffee', code='CAFE')
        self.assertContains(self.client.get('/cafe'), 'Kaffee')


@override_settings(PUBLIC_BASE_URL='https://crates.c-base.org', LABEL_FONT='baijamjuree', LABEL_WIDTH_PX=696, PRINT_COPIES=1)
class LabelSheetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member = get_user_model().objects.create_user('alice')
        cls.codes = [Crate.objects.create(name=f'Kiste {n}').code for n in range(3)]

    def setUp(self):
        self.client.force_login(self.member)
        self.url = reverse('crates:labels')

    def test_pdf_has_one_page_per_selected_crate(self):
        response = self.client.get(self.url, {'c': self.codes, 'format': 'pdf'})
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('crates-0001-0003-labels.pdf', response['Content-Disposition'])
        self.assertEqual(response.content.count(b'/Type /Page\n'), 3)

    def test_ql_file_carries_every_label_with_a_cut_after_each(self):
        labels = [(f'https://crates.c-base.org/{code}', code) for code in self.codes]
        data = labels_ql_raster(labels)
        height = render_label(*labels[0]).height
        self.assertEqual(data[:202], b'\x00' * 200 + b'\x1b\x40')
        page = 13 + 4 + 4 + 4 + 5 + height * 93 + 1
        self.assertEqual(len(data), 202 + 3 * page)
        for index in range(3):
            block = data[202 + index * page:202 + (index + 1) * page]
            # continuous tape 62 mm, number of lines, first page / following page
            self.assertEqual(block[:13], b'\x1b\x69\x7a\xce\x0a\x3e\x00' + height.to_bytes(4, 'little') + bytes([min(index, 1), 0]))
            # cut automatically, after every label, also after the last one
            self.assertEqual(block[13:25], b'\x1b\x69\x4d\x40' + b'\x1b\x69\x41\x01' + b'\x1b\x69\x4b\x08')
            self.assertEqual(block[30:33], b'\x67\x00\x5a')
            self.assertEqual(block[-1:], b'\x1a')

    def test_ql_raster_is_the_mirrored_label_inside_the_print_head(self):
        url, code = 'https://crates.c-base.org/0001', '0001'
        label = render_label(url, code)
        data = labels_ql_raster([(url, code)])
        start = 202 + 30
        rows = b''.join(data[start + row * 93 + 3:start + (row + 1) * 93] for row in range(label.height))
        printed = Image.frombytes('1', (720, label.height), rows)
        expected = Image.new('1', (720, label.height), 0)
        inverted = ImageOps.invert(label.convert('L')).convert('1')
        expected.paste(inverted.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (12, 0))
        self.assertEqual(printed.tobytes(), expected.tobytes())
        self.assertGreater(sum(printed.convert('L').tobytes()), 0)

    def test_ql_download_and_missing_selection(self):
        response = self.client.get(self.url, {'c': self.codes[:1], 'format': 'ql'})
        self.assertEqual(response['Content-Type'], 'application/octet-stream')
        self.assertIn('attachment; filename="crate-0001-ql700.bin"', response['Content-Disposition'])
        self.assertEqual(response.content, labels_ql_raster([('https://crates.c-base.org/0001', '0001')]))
        self.assertRedirects(self.client.get(self.url), reverse('crates:list'))

    @override_settings(LABEL_WIDTH_PX=500)
    def test_ql_file_needs_a_known_tape_width(self):
        response = self.client.get(self.url, {'c': self.codes, 'format': 'ql'}, follow=True)
        self.assertContains(response, 'Keine QL-Rolle')

    def test_property_label_has_three_centred_lines_across_the_tape(self):
        self.assertEqual(EXTRA_LABELS['property-of-c-base']['lines'], ['property', 'of', 'c-base e.V.'])
        label = extra_label('property-of-c-base')
        self.assertEqual((label.mode, label.width), ('1', 696))
        ink = ImageOps.invert(label.convert('L'))
        left, top, right, bottom = ink.getbbox()
        # the widest line fills the tape up to the margin, the text sits in the middle
        self.assertLessEqual(abs(left - (696 - right)), 2)
        self.assertGreater(right - left, 696 * 0.88)
        self.assertLessEqual(abs(top - (label.height - bottom)), 2)
        # three lines: two white bands between the rows that carry ink
        rows = [bool(ink.crop((0, y, 696, y + 1)).getbbox()) for y in range(label.height)]
        self.assertEqual(sum(1 for above, below in zip(rows, rows[1:]) if above and not below), 3)

    def test_one_line_property_label_is_cut_10_mm_long(self):
        self.assertEqual(EXTRA_LABELS['property-of-c-base-1-line']['lines'], ['property of c-base e.V.'])
        label = extra_label('property-of-c-base-1-line')
        # 10 mm at 300 dpi are 118 dots, 35 of them feed before and 35 after the print
        self.assertEqual((label.mode, label.size), ('1', (696, 48)))
        ink = ImageOps.invert(label.convert('L'))
        left, top, right, bottom = ink.getbbox()
        # one line, in the middle, using the height or the width up to the margin
        self.assertLessEqual(abs(left - (696 - right)), 2)
        self.assertLessEqual(abs(top - (48 - bottom)), 2)
        self.assertTrue(bottom - top >= 44 or right - left > 696 * 0.88)
        rows = [bool(ink.crop((0, y, 696, y + 1)).getbbox()) for y in range(48)]
        self.assertEqual(sum(1 for above, below in zip(rows, rows[1:]) if above != below), 0 if rows[0] else 2)
        # the three-line label keeps its size
        self.assertGreater(extra_label('property-of-c-base').height, 300)

    def test_email_label_carries_the_c_base_address_of_the_member_who_prints(self):
        member = get_user_model().objects.get(pk=self.client.session['_auth_user_id'])
        get_user_model().objects.filter(pk=member.pk).update(email='privat@example.org')
        address = f'{member.username}@c-base.org'
        page = self.client.get(reverse('crates:extra-labels'))
        self.assertContains(page, f'<code>{address}</code>')
        self.assertNotContains(page, 'privat@example.org')
        label = extra_label('email', text=address)
        preview = self.client.get(reverse('crates:extra-label', args=['email']))
        self.assertEqual(Image.open(io.BytesIO(preview.content)).size, label.size)
        # ?text= does not change whose address it is
        url = reverse('crates:extra-label-ql', args=['email'])
        self.assertEqual(self.client.get(url, {'count': '2', 'text': 'bob@c-base.org'}).content, ql_raster([label] * 2))
        with override_settings(MEMBER_EMAIL_DOMAIN='example.net'):
            other = extra_label('email', text=f'{member.username}@example.net')
            self.assertEqual(self.client.get(url).content, ql_raster([other]))

    def test_custom_label_prints_the_typed_lines(self):
        page = self.client.get(reverse('crates:extra-labels'))
        self.assertContains(page, '<textarea class="form-control label-text" name="text" rows="3" maxlength="488" required')
        self.assertContains(page, 'data-text-preview="custom"')
        url = reverse('crates:extra-label-ql', args=['custom'])
        response = self.client.get(url, {'count': '2', 'text': '  nicht   wegwerfen '})
        self.assertIn('filename="custom-2x-ql700.bin"', response['Content-Disposition'])
        label = extra_label('custom', text='nicht wegwerfen')
        self.assertEqual(response.content, ql_raster([label] * 2))
        ink = ImageOps.invert(label.convert('L'))
        left, _, right, _ = ink.getbbox()
        self.assertGreater(right - left, 696 * 0.88)
        rows = [bool(ink.crop((0, y, 696, y + 1)).getbbox()) for y in range(label.height)]
        self.assertEqual(sum(1 for above, below in zip(rows, rows[1:]) if above and not below), 1)
        # every typed line is a line of the label, as the browser sends them; empty ones are left out
        typed = self.client.get(url, {'text': 'nicht\r\n\r\n  weg-  \r\nwerfen\r\n'})
        three = extra_label('custom', text='nicht\nweg-\nwerfen')
        self.assertEqual(typed.content, ql_raster([three]))
        ink = ImageOps.invert(three.convert('L'))
        rows = [bool(ink.crop((0, y, 696, y + 1)).getbbox()) for y in range(three.height)]
        self.assertEqual(sum(1 for above, below in zip(rows, rows[1:]) if above and not below), 3)
        preview = self.client.get(reverse('crates:extra-label', args=['custom']), {'text': 'nicht\nweg-\nwerfen'})
        self.assertEqual(Image.open(io.BytesIO(preview.content)).size, three.size)
        # a short text stops growing at 25 mm plus 15 mm for every further line
        self.assertEqual(extra_label('custom', text='A').height, 295)
        self.assertEqual(extra_label('custom', text='A\nB').height, 472)
        # a long line is cut to 60 characters, more than 8 lines are left out
        self.assertEqual(self.client.get(url, {'text': 'x' * 90}).content, ql_raster([extra_label('custom', text='x' * 60)]))
        many = self.client.get(url, {'text': '\n'.join(f'zeile {number}' for number in range(12))})
        self.assertEqual(many.content, ql_raster([extra_label('custom', text='\n'.join(f'zeile {n}' for n in range(8)))]))
        # without text there is nothing to print; the preview is an empty strip
        for text in ('', '   '):
            self.assertRedirects(self.client.get(url, {'text': text}), reverse('crates:extra-labels'))
            preview = self.client.get(reverse('crates:extra-label', args=['custom']), {'text': text})
            image = Image.open(io.BytesIO(preview.content))
            self.assertEqual(image.width, 696)
            self.assertIsNone(ImageOps.invert(image.convert('L')).getbbox())
        self.assertContains(self.client.get(url, follow=True), 'Das Label hat keinen Text.')

    def test_extra_labels_page_offers_every_kind_with_a_number(self):
        page = self.client.get(reverse('crates:extra-labels'))
        self.assertContains(page, 'property of c-base e.V.')
        self.assertContains(page, reverse('crates:extra-label', args=['property-of-c-base']))
        self.assertContains(page, f'action="{reverse("crates:extra-label-ql", args=["property-of-c-base"])}"')
        self.assertContains(page, 'name="count" value="1" min="1" max="100"')
        preview = self.client.get(reverse('crates:extra-label', args=['property-of-c-base']))
        self.assertEqual(preview['Content-Type'], 'image/png')
        self.assertEqual(Image.open(io.BytesIO(preview.content)).size, extra_label('property-of-c-base').size)

    def test_extra_labels_come_as_ql_file_with_as_many_cut_labels_as_asked(self):
        url = reverse('crates:extra-label-ql', args=['property-of-c-base'])
        label = extra_label('property-of-c-base')
        response = self.client.get(url, {'count': '3'})
        self.assertEqual(response['Content-Type'], 'application/octet-stream')
        self.assertIn('attachment; filename="property-of-c-base-3x-ql700.bin"', response['Content-Disposition'])
        self.assertEqual(response.content, ql_raster([label] * 3))
        page = 13 + 4 + 4 + 4 + 5 + label.height * 93 + 1
        self.assertEqual(len(response.content), 202 + 3 * page)
        # one print-and-cut per label
        for index in range(3):
            block = response.content[202 + index * page:202 + (index + 1) * page]
            self.assertEqual(block[13:25], b'\x1b\x69\x4d\x40' + b'\x1b\x69\x41\x01' + b'\x1b\x69\x4b\x08')
            self.assertEqual(block[-1:], b'\x1a')
        # without a usable number one label, never more than 100
        self.assertEqual(self.client.get(url).content, ql_raster([label]))
        self.assertEqual(self.client.get(url, {'count': 'viele'}).content, ql_raster([label]))
        self.assertIn('-100x-', self.client.get(url, {'count': '5000'})['Content-Disposition'])
        self.assertEqual(self.client.get(reverse('crates:extra-label-ql', args=['gibtsnicht'])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self.client.get(reverse('crates:extra-labels')).status_code, 302)

    def test_list_offers_label_printing_for_the_selection(self):
        response = self.client.get(reverse('crates:list'))
        self.assertContains(response, '<option value="labels-pdf">')
        self.assertContains(response, '<option value="labels-ql">')

    def test_print_bar_leads_to_the_chosen_variant_and_keeps_selection_and_copies(self):
        url = reverse('crates:print')
        query = {'c': self.codes[:2], 'copies': '3'}
        targets = {
            'labels-pdf': '/labels/?copies=3&c=0001&c=0002&format=pdf',
            'labels-ql': '/labels/?copies=3&c=0001&c=0002&format=ql',
            'cards-a5': '/cards/?copies=3&c=0001&c=0002&format=a5',
            'cards-a6': '/cards/?copies=3&c=0001&c=0002&format=a6',
            'cards-a6-170': '/cards/?copies=3&c=0001&c=0002&format=a6-170',
            'unsinn': '/labels/?copies=3&c=0001&c=0002&format=pdf',
        }
        for what, target in targets.items():
            response = self.client.get(url, {**query, 'what': what})
            self.assertEqual(response.status_code, 302)
            self.assertCountEqual(response['Location'].split('?')[1].split('&'), target.split('?')[1].split('&'))
            self.assertEqual(response['Location'].split('?')[0], target.split('?')[0])

    def test_labels_require_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url, {'c': self.codes}).status_code, 302)


@override_settings(PUBLIC_BASE_URL='https://crates.c-base.org', LABEL_FONT='baijamjuree', LABEL_WIDTH_PX=696, PRINT_COPIES=2)
class SignTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member = get_user_model().objects.create_user('alice', password='pw')

    def setUp(self):
        self.client.force_login(self.member)
        self.url = reverse('crates:signs')

    def test_page_starts_with_the_example_and_the_dark_logo(self):
        page = self.client.get(self.url)
        self.assertContains(page, '>Gaffer-Bar</textarea>')
        self.assertContains(page, 'Do not use on walls!\nNicht an die Wände kleben!</textarea>')
        self.assertContains(page, '@page { size: A4 landscape; margin: 0; }')
        self.assertContains(page, 'name="hs" value="180"')
        self.assertContains(page, 'name="ts" value="72"')
        self.assertContains(page, '<option value="white" selected>')
        self.assertContains(page, '<option value="logo" selected>')
        self.assertContains(page, '<option value="br" selected>')
        config = page.context['sign_config']
        # on white the logo is 40C3_Logo_B.svg, and the file is there
        self.assertEqual(config['logoFiles']['logo'] + config['schemes']['white']['logo'] + '.svg', '40C3_Logo_B.svg')
        self.assertTrue((signs.ASSET_DIR / 'logos' / '40C3_Logo_B.svg').is_file())
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_every_offered_logo_font_and_decoration_exists(self):
        for prefix in signs.LOGO_FILES.values():
            for key in signs.PALETTE:
                self.assertTrue((signs.ASSET_DIR / 'logos' / f'{prefix}{key}.svg').is_file(), f'{prefix}{key}')
        for _, _, _, logo in signs.SCHEMES.values():
            self.assertIn(logo, signs.PALETTE)
        self.assertGreater(len(signs.DECO_KEYS), 60)
        for key in signs.DECO_KEYS:
            self.assertTrue((signs.ASSET_DIR / key).is_file(), key)
        css = (signs.ASSET_DIR.parent / 'sign.css').read_text()
        fonts = re.findall(r'url\("40c3/(fonts/[^"]+)"\)', css)
        self.assertEqual(len(fonts), 4)
        for font in fonts:
            self.assertTrue((signs.ASSET_DIR / font).is_file(), font)

    def test_address_describes_the_sign(self):
        page = self.client.get(self.url, {
            'h': 'T-Shirts\r\ndrucken', 't': 'Heute 18:30 Uhr', 'f': 'portrait', 's': 'dark', 'l': 'logotext', 'lc': '4',
            'p': 'tc', 'd': 'citizens/bep.svg', 'b': '1', 'hs': '120', 'ts': '5000', 'tf': 'hack',
            'q': ' https://c-base.org/ ', 'qp': 'below', 'qs': '45',
        })
        self.assertEqual(page.context['sign'], {
            'head': 'T-Shirts\ndrucken', 'text': 'Heute 18:30 Uhr', 'format': 'portrait', 'scheme': 'dark', 'logo': 'logotext',
            'logo_color': '4', 'position': 'tc', 'deco': 'citizens/bep.svg', 'frame': True, 'head_pt': 120, 'text_pt': 400,
            'text_font': 'hack', 'qr': 'https://c-base.org/', 'qr_position': 'below', 'qr_mm': 45,
        })
        self.assertContains(page, 'name="q" value="https://c-base.org/"')
        self.assertContains(page, '<option value="below" selected>')
        self.assertContains(page, 'name="qs" value="45"')
        self.assertContains(page, '@page { size: A4 portrait; margin: 0; }')
        self.assertContains(page, '<option value="citizens/bep.svg" selected>bep</option>')
        self.assertContains(page, 'name="b" value="1" checked')

    def test_unknown_values_fall_back_and_an_emptied_sign_stays_empty(self):
        page = self.client.get(self.url, {
            'h': '', 't': '', 'f': 'a3', 's': 'pink', 'l': 'x', 'lc': '12', 'p': 'zz', 'd': '../app.css', 'hs': 'gross', 'ts': '1',
        })
        sign = page.context['sign']
        self.assertEqual((sign['head'], sign['text']), ('', ''))
        self.assertEqual(
            (sign['format'], sign['scheme'], sign['logo'], sign['logo_color'], sign['position'], sign['deco']),
            ('landscape', 'white', 'logo', 'auto', 'br', ''),
        )
        self.assertEqual((sign['frame'], sign['head_pt'], sign['text_pt']), (False, 180, 12))
        # no QR code unless asked for; its place and size have defaults and limits
        self.assertEqual((sign['qr'], sign['qr_position'], sign['qr_mm']), ('', 'right', 60))
        sign = self.client.get(self.url, {'q': 'x', 'qp': 'mitte', 'qs': '999'}).context['sign']
        self.assertEqual((sign['qr'], sign['qr_position'], sign['qr_mm']), ('x', 'right', 180))
        # markup typed into a sign stays text
        page = self.client.get(self.url, {'h': '<script>alert(1)</script>'})
        self.assertNotContains(page, '<script>alert(1)</script>')
        self.assertContains(page, '&lt;script&gt;alert(1)&lt;/script&gt;</textarea>')


    def test_qr_code_of_a_sign_comes_as_svg_and_says_what_was_typed(self):
        url = reverse('crates:sign-qr')
        response = self.client.get(url, {'c': ' https://c-base.org/ '})
        self.assertEqual(response['Content-Type'], 'image/svg+xml')
        image = response.content.decode()
        code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
        code.add_data('https://c-base.org/')
        matrix = code.get_matrix()
        size = len(matrix)
        self.assertIn(f'viewBox="0 0 {size} {size}"', image)
        self.assertIn(f'<rect width="{size}" height="{size}" fill="#fff"/>', image)
        # dark modules exactly where the code has them: drawn back from the runs of the path
        drawn = [[False] * size for _ in range(size)]
        for x, y, width in re.findall(r'M(\d+) (\d+)h(\d+)v1', image):
            for column in range(int(x), int(x) + int(width)):
                drawn[int(y)][column] = True
        self.assertEqual(drawn, matrix)
        # nothing to encode, or more than a QR code holds
        self.assertEqual(self.client.get(url).status_code, 400)
        self.assertEqual(self.client.get(url, {'c': '   '}).status_code, 400)
        with mock.patch.object(signs, 'QR_MAX_CHARS', 5000):
            self.assertContains(self.client.get(url, {'c': 'x' * 4000}), 'zu lang', status_code=400)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)


class CopiesTests(TestCase):
    """As a rule every label and every card is needed twice."""

    @classmethod
    def setUpTestData(cls):
        cls.member = get_user_model().objects.create_user('alice')
        cls.codes = [Crate.objects.create(name=f'Kiste {n}').code for n in range(3)]

    def setUp(self):
        self.client.force_login(self.member)

    def pages(self, response):
        return response.content.count(b'/Type /Page\n')

    def test_labels_come_twice_by_default_and_as_often_as_asked(self):
        url = reverse('crates:labels')
        self.assertEqual(self.pages(self.client.get(url, {'c': self.codes})), 6)
        self.assertEqual(self.pages(self.client.get(url, {'c': self.codes, 'copies': '1'})), 3)
        self.assertEqual(self.pages(self.client.get(url, {'c': self.codes, 'copies': '3'})), 9)
        self.assertEqual(self.pages(self.client.get(reverse('crates:label-pdf', args=['0001']))), 2)

    def test_copies_of_a_label_follow_each_other_in_the_ql_file(self):
        response = self.client.get(reverse('crates:labels'), {'c': self.codes[:2], 'format': 'ql'})
        expected = labels_ql_raster([(f'https://crates.c-base.org/{code}', code) for code in ['0001', '0001', '0002', '0002']])
        self.assertEqual(response.content, expected)

    def test_cards_come_twice_so_one_a5_sheet_holds_both_copies(self):
        response = self.client.get(reverse('crates:cards'), {'c': self.codes, 'format': 'a5'})
        sheets = [[card['crate'].code for card in sheet] for sheet in response.context['sheets']]
        self.assertEqual(sheets, [['0001', '0001'], ['0002', '0002'], ['0003', '0003']])
        a6 = self.client.get(reverse('crates:cards'), {'c': self.codes, 'format': 'a6', 'copies': '2'})
        self.assertEqual([len(sheet) for sheet in a6.context['sheets']], [4, 2])
        single = self.client.get(reverse('crates:card', args=['0001']))
        self.assertEqual(len(single.context['cards']), 2)
        self.assertContains(single, '<title>Karte 0001')

    def test_number_of_copies_is_limited_and_nonsense_falls_back_to_the_default(self):
        url = reverse('crates:labels')
        self.assertEqual(self.pages(self.client.get(url, {'c': self.codes[:1], 'copies': '999'})), 10)
        self.assertEqual(self.pages(self.client.get(url, {'c': self.codes[:1], 'copies': '0'})), 1)
        self.assertEqual(self.pages(self.client.get(url, {'c': self.codes[:1], 'copies': 'viele'})), 2)

    def test_card_page_keeps_selection_when_switching_copies_or_format(self):
        response = self.client.get(reverse('crates:cards'), {'c': self.codes[:2], 'format': 'a6', 'copies': '3'})
        self.assertContains(response, 'c=0001&amp;c=0002&amp;format=a6&amp;copies=1')
        self.assertContains(response, 'c=0001&amp;c=0002&amp;copies=3&amp;format=a5')

    def test_list_and_crate_page_offer_the_default_number_of_copies(self):
        self.assertContains(self.client.get(reverse('crates:list')), 'name="copies" value="2"')
        page = self.client.get('/0001')
        self.assertContains(page, 'Label als PDF (2×)')
        self.assertContains(page, 'Karte DIN A5 (2×)')


class AppInstallTests(TestCase):
    """Installing on the phone as an app (PWA)."""

    def test_manifest_is_public_and_points_to_existing_icons(self):
        from django.contrib.staticfiles import finders

        response = self.client.get('/manifest.webmanifest')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/manifest+json')
        data = response.json()
        self.assertEqual((data['start_url'], data['scope'], data['display']), ('/', '/', 'standalone'))
        self.assertEqual({icon['sizes'] for icon in data['icons']}, {'192x192', '512x512'})
        self.assertIn('maskable', [icon['purpose'] for icon in data['icons']])
        self.assertEqual([shortcut['url'] for shortcut in data['shortcuts']], ['/scan/'])
        for icon in data['icons']:
            path = finders.find(icon['src'].removeprefix('/static/'))
            self.assertIsNotNone(path, icon['src'])
            with Image.open(path) as image:
                self.assertEqual(f'{image.width}x{image.height}', icon['sizes'])

    def test_pages_link_the_manifest(self):
        response = self.client.get(reverse('login'))
        self.assertContains(response, '<link rel="manifest" href="/manifest.webmanifest">')
        self.assertContains(response, 'apple-touch-icon')


class ThemeTests(TestCase):
    """The colour variants "amber" and "lime", chosen in the navigation."""

    def test_every_page_offers_the_switch_with_and_without_login(self):
        login = self.client.get(reverse('login'))
        self.client.force_login(get_user_model().objects.create_user('alice'))
        for response in (login, self.client.get(reverse('crates:list'))):
            # the scanner is in the bar itself, only for members
            self.assertContains(response, 'class="nav-scan', count=0 if response is login else 1)
            for variant in ('default', 'amber', 'lime'):
                self.assertContains(response, f'class="dropdown-item" data-cbase-theme-set="{variant}"', count=1)
            for file in ('c-base-bootstrap/css/c-base-amber.css', 'c-base-bootstrap/css/c-base-lime.css',
                         'crates/theme-amber.css', 'crates/theme-lime.css', 'c-base-bootstrap/js/c-base-theme.js'):
                self.assertContains(response, f'/static/{file}"')

    def test_theme_files_and_the_font_are_served_as_static_files(self):
        from django.contrib.staticfiles import finders

        for file in ('css/c-base-amber.css', 'css/c-base-lime.css', 'js/c-base-theme.js', 'fonts/Orbitron.ttf'):
            self.assertIsNotNone(finders.find(f'c-base-bootstrap/{file}'), file)
        self.assertIsNotNone(finders.find('crates/theme-amber.css'))
        self.assertIsNotNone(finders.find('crates/theme-lime.css'))

    def test_recorded_fingerprint_is_the_one_of_the_theme(self):
        # The build of the container compares the two to notice an outdated theme.
        # Fails after moving the submodule: run `python deploy/theme_hash.py --write`.
        import importlib.util
        from django.conf import settings

        spec = importlib.util.spec_from_file_location('theme_hash', settings.BASE_DIR / 'deploy' / 'theme_hash.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.theme_hash(), module.recorded_hash())


@override_settings(
    PUBLIC_BASE_URL='https://crates.c-base.org', MAIL_ENABLED=True, REMINDER_INTERVAL_DAYS=7,
    MEMBER_EMAIL_DOMAIN='c-base.org', DEFAULT_FROM_EMAIL='crates@c-base.org',
)
class ReminderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.manager = users.create_user('mona', first_name='Mona', email='mona@example.org')
        cls.manager.groups.add(Group.objects.get(name='Manager'))
        cls.alice = users.create_user('alice', first_name='Alice', last_name='Liddell', email='alice@example.org')
        cls.bob = users.create_user('bob')
        cls.unknown = get_user_model().unknown()

        def crate(name, *members, **fields):
            crate = Crate.objects.create(name=name, **fields)
            crate.responsible.set(members)
            return crate

        cls.lid = crate('Kabel', cls.alice, needs_attention=True, attention_note='Deckel geht nicht zu\nzu voll')
        cls.shared = crate('Werkzeug', cls.alice, cls.bob, needs_attention=True)
        cls.orphan = crate('Fundsachen', cls.unknown, needs_attention=True, attention_note='stinkt')
        cls.fine = crate('Ordentlich', cls.bob)
        cls.url = reverse('crates:remind')

    def setUp(self):
        self.client.force_login(self.manager)

    def test_only_managers_and_superusers_may_remind(self):
        self.assertContains(self.client.get(reverse('crates:list')), self.url)
        self.client.force_login(self.alice)
        self.assertNotContains(self.client.get(reverse('crates:list')), self.url)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url).status_code, 403)
        self.assertEqual(mail.outbox, [])
        self.client.force_login(get_user_model().objects.create_superuser('root'))
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_preview_lists_who_gets_which_crates_and_sends_nothing(self):
        response = self.client.get(self.url)
        plan = response.context['plan']
        self.assertEqual(
            [(reminder.address, [crate.code for crate in reminder.crates]) for reminder in plan.reminders],
            [('alice@example.org', [self.lid.code, self.shared.code]), ('bob@c-base.org', [self.shared.code])],
        )
        self.assertEqual(plan.unreachable, [self.orphan])
        self.assertContains(response, '2 Mails verschicken')
        self.assertEqual(mail.outbox, [])

    def test_one_mail_per_person_with_note_and_link(self):
        response = self.client.post(self.url)
        self.assertRedirects(response, f"{reverse('crates:list')}?attention=1")
        self.assertEqual([message.to for message in mail.outbox], [['alice@example.org'], ['bob@c-base.org']])
        to_alice, to_bob = mail.outbox
        self.assertEqual(to_alice.subject, '2 deiner c-base cargo crates brauchen Aufmerksamkeit')
        self.assertEqual(to_alice.reply_to, ['mona@example.org'])
        self.assertEqual(to_alice.from_email, 'crates@c-base.org')
        self.assertIn('Hallo Alice,', to_alice.body)
        self.assertIn(f'  {self.lid.code} Kabel\n  Deckel geht nicht zu\n  zu voll\n  https://crates.c-base.org/{self.lid.code}', to_alice.body)
        self.assertIn(f'  {self.shared.code} Werkzeug\n  (ohne Bemerkung)\n', to_alice.body)
        self.assertEqual(to_bob.subject, f'c-base cargo crate {self.shared.code} braucht Aufmerksamkeit')
        self.assertIn('Hallo bob,', to_bob.body)
        self.assertNotIn('Kabel', to_bob.body)
        for message in mail.outbox:
            self.assertNotIn('Fundsachen', message.body)
            self.assertNotIn('Ordentlich', message.body)

    def test_reminded_crates_get_no_second_mail_until_the_interval_is_over(self):
        self.client.post(self.url)
        self.lid.refresh_from_db()
        self.orphan.refresh_from_db()
        self.assertIsNotNone(self.lid.attention_reminded_at)
        self.assertIsNone(self.orphan.attention_reminded_at)
        self.assertContains(self.client.get(self.lid.get_absolute_url()), 'zuletzt per Mail erinnert')
        mail.outbox.clear()
        response = self.client.get(self.url)
        self.assertEqual(response.context['plan'].reminders, [])
        self.assertEqual(response.context['plan'].recent, [self.lid, self.shared])
        self.client.post(self.url)
        self.assertEqual(mail.outbox, [])
        # once the waiting period is over it works again
        Crate.objects.filter(pk=self.lid.pk).update(attention_reminded_at=timezone.now() - timedelta(days=8))
        self.client.post(self.url)
        self.assertEqual([message.to for message in mail.outbox], [['alice@example.org']])
        self.assertNotIn('Werkzeug', mail.outbox[0].body)

    def test_a_new_problem_on_the_same_crate_may_be_reported_right_away(self):
        self.client.post(self.url)
        self.lid.needs_attention = False
        self.lid.save()
        self.assertIsNone(self.lid.attention_reminded_at)
        self.lid.needs_attention = True
        self.lid.save()
        mail.outbox.clear()
        self.client.post(self.url)
        self.assertEqual([message.to for message in mail.outbox], [['alice@example.org']])

    def test_failed_mail_is_reported_and_its_crates_stay_due(self):
        def send(message, *args, **kwargs):
            if message.to == ['alice@example.org']:
                raise OSError('Postfach kaputt')
            mail.outbox.append(message)
            return 1

        with mock.patch('django.core.mail.EmailMessage.send', send), self.assertLogs('crates.reminders', 'ERROR'):
            response = self.client.post(self.url, follow=True)
        self.assertContains(response, 'Nicht verschickt werden konnte die Mail an: Alice Liddell.')
        self.assertContains(response, '1 Mail verschickt, zu 1 Crate.')
        self.lid.refresh_from_db()
        self.shared.refresh_from_db()
        self.assertIsNone(self.lid.attention_reminded_at)
        # Bob got his mail about the shared crate
        self.assertIsNotNone(self.shared.attention_reminded_at)

    @override_settings(MAIL_ENABLED=False)
    def test_without_mail_setup_nothing_is_sent_or_marked(self):
        self.assertContains(self.client.get(self.url), 'EMAIL_HOST')
        self.client.post(self.url)
        self.assertEqual(mail.outbox, [])
        self.lid.refresh_from_db()
        self.assertIsNone(self.lid.attention_reminded_at)
