"""
Tests for the lister's inbox: inquiries received are shown on the lister's own
listing page, and only the lister can accept or decline them.

Run with:  python manage.py test listings.test_inbox
"""

from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse

from accounts.models import UnleasedUser
from .models import Inquiry, Listing

START = date.today() + timedelta(days=30)
END = START + timedelta(days=90)


class ListerInboxTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.lister = UnleasedUser.objects.create_user(
            username='lister', password='Sublease#2026', email='lister@illinois.edu')
        cls.seeker = UnleasedUser.objects.create_user(
            username='seeker', password='Sublease#2026', email='seeker@illinois.edu')
        cls.other = UnleasedUser.objects.create_user(
            username='other', password='Sublease#2026', email='other@illinois.edu')
        cls.listing = Listing.objects.create(
            lister=cls.lister, title='Inbox room', description='A room.',
            monthly_rent=700, street_address='1 Secret St', bedrooms=1, bathrooms=1,
            available_from=START, available_until=END,
        )
        cls.inquiry = Inquiry.objects.create(
            listing=cls.listing, seeker=cls.seeker, message='Is the room still free in January?')

    def detail(self):
        return self.client.get(self.listing.get_absolute_url()).content.decode()

    def respond_url(self, inquiry=None):
        return reverse('listings:inquiry_respond', args=[self.listing.pk, (inquiry or self.inquiry).pk])

    # ---- who can see the inbox ----
    def test_lister_sees_received_inquiries(self):
        self.client.login(username='lister', password='Sublease#2026')
        html = self.detail()
        self.assertIn('Inquiries received (1)', html)
        self.assertIn('Is the room still free in January?', html)
        self.assertIn('seeker', html)

    def test_empty_inbox_shows_a_message(self):
        self.inquiry.delete()
        self.client.login(username='lister', password='Sublease#2026')
        self.assertIn('No inquiries yet', self.detail())

    def test_other_users_and_visitors_do_not_see_the_inbox(self):
        for username in (None, 'seeker', 'other'):
            with self.subTest(user=username):
                self.client.logout()
                if username:
                    self.client.login(username=username, password='Sublease#2026')
                html = self.detail()
                self.assertNotIn('Inquiries received', html)
                self.assertNotIn('Is the room still free in January?', html)

    # ---- accept and decline ----
    def test_accept_marks_inquiry_and_reveals_address_to_seeker(self):
        self.client.login(username='lister', password='Sublease#2026')
        response = self.client.post(self.respond_url(), {'decision': 'accept'})
        self.assertRedirects(response, self.listing.get_absolute_url())
        self.inquiry.refresh_from_db()
        self.assertEqual(self.inquiry.status, Inquiry.Status.ACCEPTED)
        self.client.logout()
        self.client.login(username='seeker', password='Sublease#2026')
        self.assertIn('1 Secret St', self.client.get(reverse('listings:inquiries')).content.decode())

    def test_decline_marks_inquiry_and_keeps_address_hidden(self):
        self.client.login(username='lister', password='Sublease#2026')
        self.client.post(self.respond_url(), {'decision': 'decline'})
        self.inquiry.refresh_from_db()
        self.assertEqual(self.inquiry.status, Inquiry.Status.DECLINED)
        self.client.logout()
        self.client.login(username='seeker', password='Sublease#2026')
        self.assertNotIn('1 Secret St', self.client.get(reverse('listings:inquiries')).content.decode())

    def test_lister_can_change_their_mind(self):
        self.client.login(username='lister', password='Sublease#2026')
        self.client.post(self.respond_url(), {'decision': 'accept'})
        self.client.post(self.respond_url(), {'decision': 'decline'})
        self.inquiry.refresh_from_db()
        self.assertEqual(self.inquiry.status, Inquiry.Status.DECLINED)

    def test_unknown_decision_changes_nothing(self):
        self.client.login(username='lister', password='Sublease#2026')
        self.client.post(self.respond_url(), {'decision': 'banana'})
        self.inquiry.refresh_from_db()
        self.assertEqual(self.inquiry.status, Inquiry.Status.PENDING)

    # ---- access control ----
    def test_only_the_lister_can_respond(self):
        for username in ('seeker', 'other'):
            with self.subTest(user=username):
                self.client.logout()
                self.client.login(username=username, password='Sublease#2026')
                response = self.client.post(self.respond_url(), {'decision': 'accept'})
                self.assertEqual(response.status_code, 404)
                self.inquiry.refresh_from_db()
                self.assertEqual(self.inquiry.status, Inquiry.Status.PENDING)

    def test_anonymous_is_sent_to_login(self):
        response = self.client.post(self.respond_url(), {'decision': 'accept'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].startswith(reverse('account_login')))
        self.inquiry.refresh_from_db()
        self.assertEqual(self.inquiry.status, Inquiry.Status.PENDING)

    def test_get_is_not_allowed(self):
        self.client.login(username='lister', password='Sublease#2026')
        self.assertEqual(self.client.get(self.respond_url()).status_code, 405)

    def test_inquiry_from_another_listing_cannot_be_changed_through_this_one(self):
        other_listing = Listing.objects.create(
            lister=self.other, title='Other room', description='x', monthly_rent=500,
            street_address='2 Other St', bedrooms=1, bathrooms=1,
            available_from=START, available_until=END)
        foreign = Inquiry.objects.create(listing=other_listing, seeker=self.seeker, message='Hi')
        self.client.login(username='lister', password='Sublease#2026')
        url = reverse('listings:inquiry_respond', args=[self.listing.pk, foreign.pk])
        self.assertEqual(self.client.post(url, {'decision': 'accept'}).status_code, 404)
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, Inquiry.Status.PENDING)

    # ---- My listings badge ----
    def test_my_listings_flags_pending_inquiries(self):
        self.client.login(username='lister', password='Sublease#2026')
        html = self.client.get(reverse('listings:mine')).content.decode()
        self.assertIn('1 new inquiry', html)
        self.client.post(self.respond_url(), {'decision': 'accept'})
        html = self.client.get(reverse('listings:mine')).content.decode()
        self.assertNotIn('new inquir', html)
