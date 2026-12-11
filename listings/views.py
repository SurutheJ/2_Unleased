import csv
from functools import wraps
import json
import math
import time
from io import BytesIO

import matplotlib
matplotlib.use('Agg')  # non-interactive backend: no display server needed, safe on any host
import matplotlib.pyplot as plt
import requests
import vl_convert

from django.conf import settings
from django.db.models import Avg, Count, Q
from django.http import Http404
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.template import loader
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.views import View
from django.views.decorators.http import require_POST
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView

from accounts.models import UnleasedUser
from . import ai_external, ai_local, ai_metrics
from .forms import ListingForm
from .models import AIRequestLog, Inquiry, InquiryMessage, Listing


def allow_cross_origin(view):
    """
    Add Access-Control-Allow-Origin: * to a public, read-only API response.

    Browsers block a page on one site (e.g. the online Vega-Lite editor at
    vega.github.io) from reading JSON from another site unless that site says
    it's allowed. These endpoints only expose public listing data, so any
    origin may read them. No cookies or private data are involved.
    """
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response['Access-Control-Allow-Origin'] = '*'
        return response
    return wrapped


def api_login_required(view):
    """
    Like @login_required, but for JSON APIs: a logged-out request gets a
    401 JSON error instead of being redirected to the HTML login page,
    which a script or chart could not use anyway.
    """
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse(
                {'error': 'Authentication required. Log in to use this API.',
                 'login_url': request.build_absolute_uri(reverse('account_login'))},
                status=401,
            )
        return view(request, *args, **kwargs)
    return wrapped

# All four list views share ONE template. The views differ in how they fetch
# and pass the data; the page itself looks the same. `view_label` is only a
# small tag shown on the page so you can tell which view produced it.
LIST_TEMPLATE = 'listings/listing_list.html'


# ---------------------------------------------------------------------------
# Function-based views
# ---------------------------------------------------------------------------

def home(request):
    """
    Home page (/): a welcome header, the total number of listings,
    and the three newest listings that are still available.
    """
    context = {
        'featured': Listing.objects.filter(status=Listing.Status.AVAILABLE).prefetch_related('media')[:3],
        'total_listings': Listing.objects.count(),
    }
    return render(request, 'listings/home.html', context)


def listing_manual(request):
    """FBV 1: load the template by hand and wrap the result in HttpResponse."""
    template = loader.get_template(LIST_TEMPLATE)
    context = {
        'listings': Listing.objects.select_related('lister'),
        'view_label': 'HttpResponse + loader.get_template()',
    }
    return HttpResponse(template.render(context, request))


def listing_render(request):
    """FBV 2: query the model and use the render() shortcut."""
    context = {
        'listings': Listing.objects.select_related('lister'),
        'view_label': 'render() shortcut',
    }
    return render(request, LIST_TEMPLATE, context)


# ---------------------------------------------------------------------------
# Class-based views
# ---------------------------------------------------------------------------

class ListingBaseView(View):
    """CBV 1: plain View; query the model manually inside get()."""

    def get(self, request):
        context = {
            'listings': Listing.objects.filter(status=Listing.Status.AVAILABLE),
            'view_label': 'Base CBV (View), available listings only',
        }
        return render(request, LIST_TEMPLATE, context)


class ListingListView(ListView):
    """CBV 2: generic ListView (its default template is listings/listing_list.html)."""
    model = Listing
    queryset = Listing.objects.prefetch_related('media')   # cover photos without one query per card
    template_name = LIST_TEMPLATE
    context_object_name = 'listings'
    extra_context = {'view_label': 'Generic ListView'}


class ListingDetailView(DetailView):
    """
    Generic DetailView, adapted to also handle POST on the same URL
    (/listings/<pk>/):
      GET  -> the default DetailView behaviour: show the listing.
      POST -> create an Inquiry for the seeker who submitted the
              "Inquire about this listing" form on that page.

    This is real data modification (a new Inquiry row), so it goes through
    POST + {% csrf_token %}, not GET query params like listing_search().
    """
    model = Listing
    context_object_name = 'listing'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # The lister's inbox: only the owner of this listing ever gets the list,
        # so other visitors cannot see who inquired or what they wrote.
        user = self.request.user
        if user.is_authenticated and user.pk == self.object.lister_id:
            context['received_inquiries'] = list(
                self.object.inquiries.select_related('seeker').prefetch_related('messages__sender').order_by('-created_at'))
        return context

    def post(self, request, *args, **kwargs):
        # Anyone can view a listing, but sending an inquiry needs an account.
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())

        self.object = self.get_object()
        message = request.POST.get('message', '').strip()
        error = ''
        sent = False

        if not message:
            error = 'Please include a short message for the lister.'
        elif request.user.pk == self.object.lister_id:
            error = "You can't send an inquiry about your own listing."
        else:
            # get_or_create respects the unique_inquiry_per_seeker_listing
            # constraint: resubmitting the form won't create duplicate rows.
            Inquiry.objects.get_or_create(
                listing=self.object,
                seeker=request.user,
                defaults={'message': message},
            )
            sent = True

        context = self.get_context_data(inquiry_error=error, inquiry_sent=sent)
        return self.render_to_response(context)


@login_required
@require_POST
def inquiry_respond(request, pk, inquiry_pk):
    """
    POST /listings/<pk>/inquiries/<inquiry_pk>/respond/ : the lister accepts or declines an inquiry.

    The listing is looked up with lister=request.user, so anyone who does not own it
    gets a 404 and cannot change another lister's inquiries by guessing ids.
    Accepting is what lets the seeker see the street address (see "My inquiries").
    """
    listing = get_object_or_404(Listing, pk=pk, lister=request.user)
    inquiry = get_object_or_404(Inquiry, pk=inquiry_pk, listing=listing)
    decision = request.POST.get('decision')
    if decision == 'accept':
        inquiry.status = Inquiry.Status.ACCEPTED
        messages.success(request, f'Accepted. {inquiry.seeker.username} can now see the address.')
    elif decision == 'decline':
        inquiry.status = Inquiry.Status.DECLINED
        messages.success(request, f'Declined the inquiry from {inquiry.seeker.username}.')
    else:
        messages.error(request, 'Choose Accept or Decline.')
        return redirect(listing.get_absolute_url())
    inquiry.save(update_fields=['status', 'updated_at'])
    return redirect(listing.get_absolute_url())


MAX_INQUIRY_MESSAGE_CHARS = 2000


@login_required
@require_POST
def inquiry_reply(request, inquiry_pk):
    """
    POST /listings/inquiries/<inquiry_pk>/reply/ : add a message to an inquiry's conversation.

    Only the two people in the conversation can post: the seeker who sent the inquiry and the
    lister who owns the listing. Anyone else gets a 404. Once the lister declines, the
    conversation is closed until they accept again.
    """
    inquiry = get_object_or_404(Inquiry.objects.select_related('listing'), pk=inquiry_pk)
    is_lister = request.user.pk == inquiry.listing.lister_id
    if not (is_lister or request.user.pk == inquiry.seeker_id):
        raise Http404("No such conversation.")
    if is_lister:
        back = f'{inquiry.listing.get_absolute_url()}#inquiry-{inquiry.pk}'
    else:
        back = f"{reverse('listings:inquiries')}#inquiry-{inquiry.pk}"

    body = request.POST.get('body', '').strip()
    if inquiry.status == Inquiry.Status.DECLINED:
        messages.error(request, 'This inquiry was declined, so the conversation is closed.')
    elif not body:
        messages.error(request, 'Type a message before sending.')
    elif len(body) > MAX_INQUIRY_MESSAGE_CHARS:
        messages.error(request, f'Messages can be up to {MAX_INQUIRY_MESSAGE_CHARS:,} characters.')
    else:
        InquiryMessage.objects.create(inquiry=inquiry, sender=request.user, body=body)
        messages.success(request, 'Message sent.')
    return redirect(back)


# ---------------------------------------------------------------------------
# A3 Section 2: search and ORM queries
# ---------------------------------------------------------------------------

def listing_search(request):
    """
    PUBLIC search, submitted with GET.

    The filters live in the URL (e.g. /listings/search/?q=furnished&max_rent=800),
    so the same link always loads the same results. A student can bookmark it
    or paste it in a group chat and their roommate sees the exact same list.
    Nothing here is private, so there is no reason to hide it in a POST body.
    """
    q = request.GET.get('q', '').strip()
    max_rent = request.GET.get('max_rent', '').strip()
    min_bedrooms = request.GET.get('min_bedrooms', '').strip()
    lister_name = request.GET.get('lister', '').strip()
    status = request.GET.get('status', '').strip()

    results = Listing.objects.select_related('lister')

    if q:
        # Keyword search across several text fields (OR, using Q objects).
        results = results.filter(
            Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(building_name__icontains=q)
        )
    if max_rent.isdigit():
        results = results.filter(monthly_rent__lte=max_rent)
    if min_bedrooms.isdigit():
        results = results.filter(bedrooms__gte=min_bedrooms)
    if lister_name:
        # Relationship-spanning lookup: Listing -> lister (UnleasedUser).
        # The double underscore follows the ForeignKey into the user table.
        results = results.filter(
            Q(lister__first_name__icontains=lister_name)
            | Q(lister__last_name__icontains=lister_name)
            | Q(lister__username__icontains=lister_name)
        )
    if status in Listing.Status.values:
        results = results.filter(status=status)

    searched = any([q, max_rent, min_bedrooms, lister_name, status])

    context = {
        'results': results,
        'searched': searched,
        'total_listings': Listing.objects.count(),
        'status_choices': Listing.Status.choices,
        # Echo the inputs back so the form keeps what the user typed.
        'form_values': {
            'q': q,
            'max_rent': max_rent,
            'min_bedrooms': min_bedrooms,
            'lister': lister_name,
            'status': status,
        },
    }
    return render(request, 'listings/listing_search.html', context)


class InquiryLookupView(LoginRequiredMixin, View):
    """
    "My inquiries": the logged-in seeker's own inquiries and their status.

    Before A5 this page looked inquiries up by a typed .edu email (sent with
    POST so it stayed out of the URL), which meant anyone who knew someone's
    email could see their inquiries. Now it requires login and only ever
    shows request.user's own inquiries, so there is nothing to type or leak.
    Accepted inquiries still reveal the listing's private street address.
    """
    template_name = 'listings/inquiry_lookup.html'

    def get(self, request):
        inquiries = (
            Inquiry.objects
            .filter(seeker=request.user)        # only your own
            .select_related('listing')
            .prefetch_related('messages__sender')
        )
        return render(request, self.template_name, {'inquiries': inquiries})


@login_required
def listing_insights(request):
    """
    Insights page: summary numbers computed by the database with the ORM.

    Totals use .count() / .aggregate(), which return ONE value for the whole table.
    Grouped summaries use .values(...).annotate(Count(...)), which works like
    SQL GROUP BY and returns one row per group.
    """
    # --- Totals (one number each) ---
    totals = {
        'listings': Listing.objects.count(),
        'available': Listing.objects.filter(status=Listing.Status.AVAILABLE).count(),
        'inquiries': Inquiry.objects.count(),
        'avg_rent': Listing.objects.aggregate(avg=Avg('monthly_rent'))['avg'],
    }

    # --- Grouped summary 1: how many listings are in each status ---
    # SQL: SELECT status, COUNT(id) FROM listing GROUP BY status
    status_labels = dict(Listing.Status.choices)
    by_status = [
        {**row, 'label': status_labels.get(row['status'], row['status'])}
        for row in (
            Listing.objects
            .values('status')
            .annotate(total=Count('id'), avg_rent=Avg('monthly_rent'))
            .order_by('-total', 'status')
        )
    ]

    # --- Grouped summary 2: listings per lister (spans Listing -> lister) ---
    by_lister = (
        Listing.objects
        .values('lister__username', 'lister__first_name', 'lister__last_name')
        .annotate(total=Count('id'), avg_rent=Avg('monthly_rent'))
        .order_by('-total', 'lister__username')
    )

    # --- Grouped summary 3: which listings get the most inquiries ---
    # annotate() on the reverse relation 'inquiries' (Inquiry.listing related_name)
    most_inquired = (
        Listing.objects
        .annotate(num_inquiries=Count('inquiries'))
        .filter(num_inquiries__gt=0)
        .order_by('-num_inquiries', 'title')
    )

    context = {
        'totals': totals,
        'by_status': by_status,
        'by_lister': by_lister,
        'most_inquired': most_inquired,
    }
    return render(request, 'listings/listing_insights.html', context)


# Matches the badge colors already used for each status in static/css/base.css,
# so the chart and the rest of the UI agree on what each status "means".
STATUS_COLORS = {
    Listing.Status.AVAILABLE: '#17683A',
    Listing.Status.PENDING: '#8A5A00',
    Listing.Status.FILLED: '#9A2A18',
}


@login_required
def listing_status_chart(request):
    """
    Renders a bar chart of listing counts per status as a PNG image.

    The ORM does the aggregation (one GROUP BY query); matplotlib only
    draws the numbers it's handed. The figure is written to an in-memory
    BytesIO buffer rather than a temp file on disk, and explicitly closed
    with plt.close(fig) afterwards — each request would otherwise leak
    the figure's memory for the lifetime of the server process.
    """
    status_labels = dict(Listing.Status.choices)
    counts = (
        Listing.objects
        .values('status')
        .annotate(total=Count('id'))
        .order_by('status')
    )
    # Always show all three statuses, even ones with zero listings right now.
    totals_by_status = {row['status']: row['total'] for row in counts}
    labels = [status_labels[s] for s in Listing.Status.values]
    values = [totals_by_status.get(s, 0) for s in Listing.Status.values]
    colors = [STATUS_COLORS[s] for s in Listing.Status.values]

    fig, ax = plt.subplots(figsize=(5, 3.5), dpi=120)
    bars = ax.bar(labels, values, color=colors)
    ax.bar_label(bars, padding=3)
    ax.set_title('Listings by status')
    ax.set_xlabel('Status')
    ax.set_ylabel('Number of listings')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.yaxis.get_major_locator().set_params(integer=True)
    ax.legend(
        handles=[
            plt.Rectangle((0, 0), 1, 1, color=STATUS_COLORS[s])
            for s in Listing.Status.values
        ],
        labels=labels,
        title='Status',
        loc='upper right',
        frameon=False,
    )
    fig.tight_layout()

    buffer = BytesIO()
    fig.savefig(buffer, format='png')
    plt.close(fig)  # free the figure's memory now that it's in `buffer`
    buffer.seek(0)
    return HttpResponse(buffer.getvalue(), content_type='image/png')


# ---------------------------------------------------------------------------
# A3 Section 6: JSON APIs
# ---------------------------------------------------------------------------

def _filter_listings(request):
    """Shared query-param filtering, reused by the API and its plain-text twin."""
    q = request.GET.get('q', '').strip()
    max_rent = request.GET.get('max_rent', '').strip()
    min_bedrooms = request.GET.get('min_bedrooms', '').strip()
    status = request.GET.get('status', '').strip()

    results = Listing.objects.select_related('lister')
    if q:
        results = results.filter(
            Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(building_name__icontains=q)
        )
    if max_rent.isdigit():
        results = results.filter(monthly_rent__lte=max_rent)
    if min_bedrooms.isdigit():
        results = results.filter(bedrooms__gte=min_bedrooms)
    if status in Listing.Status.values:
        results = results.filter(status=status)
    return results


@api_login_required
def listing_api(request):
    """
    Public JSON API (FBV): GET /listings/api/?q=...&max_rent=...&status=...

    Same filters as listing_search(), but instead of rendering HTML for a
    person, it returns machine-readable JSON for another program to consume.
    JsonResponse serializes the dict to JSON and sets
    Content-Type: application/json automatically.
    """
    results = _filter_listings(request)
    data = {
        'count': results.count(),
        'results': [
            {
                'id': listing.id,
                'title': listing.title,
                'monthly_rent': str(listing.monthly_rent),
                'bedrooms': listing.bedrooms,
                'bathrooms': str(listing.bathrooms),
                'status': listing.status,
                'lister': listing.lister.username,
                'url': listing.get_absolute_url(),
            }
            for listing in results
        ],
    }
    return JsonResponse(data)


@api_login_required
def listing_api_text(request):
    """
    Same data and same query-param filters as listing_api(), but returned
    with a plain HttpResponse as tab-separated text instead of JSON.

    Compare this response's Content-Type header (text/plain) against
    listing_api()'s (application/json) — same underlying queryset, two very
    different responses depending on which HttpResponse subclass builds it.
    """
    results = _filter_listings(request)
    lines = [
        f"{listing.id}\t{listing.title}\t${listing.monthly_rent}/mo\t{listing.status}"
        for listing in results
    ]
    return HttpResponse('\n'.join(lines) or 'No listings match.', content_type='text/plain')


@allow_cross_origin
def listing_api_by_status(request):
    """
    THE PUBLIC API (A5 Part 3): no login needed, open to other sites (CORS).
    Every other JSON API in this file requires login.

    Chart-ready JSON (FBV): GET /listings/api/by-status/

    Same GROUP BY as the Insights page's "by status" table, but returned as
    a flat JSON array (not wrapped in a {"results": [...]} envelope) so it
    can be pointed at directly from a Vega-Lite spec's data.url. Always
    includes all three statuses, even ones with zero listings right now, so
    the bar chart doesn't silently drop a category.
    """
    status_labels = dict(Listing.Status.choices)
    counts = (
        Listing.objects
        .values('status')
        .annotate(total=Count('id'))
        .order_by('status')
    )
    totals_by_status = {row['status']: row['total'] for row in counts}
    data = [
        {'status': status_labels[s], 'total': totals_by_status.get(s, 0)}
        for s in Listing.Status.values
    ]
    return JsonResponse(data, safe=False)


@login_required
def vega_charts(request):
    """Page embedding the two Vega-Lite charts, each reading a listings:api* endpoint directly."""
    return render(request, 'listings/vega_charts.html')


# ---------------------------------------------------------------------------
# A4 Part 1: dedicated chart endpoints (/vega-lite/chart1.png, chart1.json, ...)
# ---------------------------------------------------------------------------

# The .vl.json files in docs/vega-lite/ (built in the Vega-Lite editor) are the
# single source of truth for both charts. Each entry names the internal API the
# chart reads from: the route (for data.url) and the view function behind it.
VEGA_SPEC_DIR = settings.BASE_DIR / 'docs' / 'vega-lite'
VEGA_CHARTS = {
    'chart1': {
        'file': 'chart1-bar-by-status.vl.json',
        'api_route': 'listings:api_by_status',
        'api_view': listing_api_by_status,
        'public': True,      # built on the public API
    },
    'chart2': {
        'file': 'chart2-scatter-rent-vs-bedrooms.vl.json',
        'api_route': 'listings:api',
        'api_view': listing_api,
        'public': False,     # built on a protected API, so login required
    },
}


def _vega_spec(request, chart):
    """Load a chart's spec and point data.url at THIS server's internal API."""
    config = VEGA_CHARTS.get(chart)
    if config is None:
        raise Http404(f'No chart named {chart!r}.')
    spec = json.loads((VEGA_SPEC_DIR / config['file']).read_text())
    spec['data']['url'] = request.build_absolute_uri(reverse(config['api_route']))
    return spec, config


@allow_cross_origin
def vega_chart_spec(request, chart):
    """
    GET /vega-lite/<chart>.json: the chart's Vega-Lite spec.

    data.url is the absolute URL of the internal API on whichever host serves
    this (localhost or PythonAnywhere), so this link can be pasted straight
    into the online Vega-Lite editor and the chart loads live data.
    """
    spec, config = _vega_spec(request, chart)
    if not config['public'] and not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required for this chart.'}, status=401)
    return JsonResponse(spec, json_dumps_params={'indent': 2})


def vega_chart_png(request, chart):
    """
    GET /vega-lite/<chart>.png: the same Vega-Lite chart rendered to a PNG on
    the server (with vl-convert), returned with HttpResponse as image/png.

    The browser-embedded charts let the browser fetch data.url. A server-side
    render can't make an HTTP request back to its own site (PythonAnywhere's
    free tier blocks that), so instead we call the very same internal API view
    the URL points to and hand its JSON rows to the renderer for this one
    request. Nothing is stored; the spec files themselves still use data.url.
    The PNG is built in memory and sent as bytes, never written to disk.
    """
    spec, config = _vega_spec(request, chart)
    if not config['public'] and not request.user.is_authenticated:
        return HttpResponse('Log in to view this chart.', status=401, content_type='text/plain')
    api_payload = json.loads(config['api_view'](request).content)

    data_format = spec['data'].get('format', {})
    rows = api_payload[data_format['property']] if 'property' in data_format else api_payload
    spec['data'] = {'values': rows}
    if 'parse' in data_format:
        spec['data']['format'] = {'parse': data_format['parse']}

    png_bytes = vl_convert.vegalite_to_png(spec, scale=2)
    return HttpResponse(png_bytes, content_type='image/png')


# ---------------------------------------------------------------------------
# A4 Part 2: external API integration (keyless) + triangulation
# ---------------------------------------------------------------------------

# UIUC's Alma Mater statue — used as the fixed "campus center" reference point.
CAMPUS_LAT = 40.1020
CAMPUS_LON = -88.2272

# Nominatim (OpenStreetMap) requires a descriptive User-Agent identifying the
# app, not a browser string, as a condition of its free/keyless usage policy.
GEOCODER_USER_AGENT = 'Unleased-DjangoCourseProject/1.0 (+https://github.com/SurutheJ/2_Unleased)'


def _haversine_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance between two lat/lon points, in miles."""
    earth_radius_miles = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return earth_radius_miles * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


@api_login_required
def listing_proximity(request):
    """
    PUBLIC JSON API (FBV): GET /listings/api/proximity/?listing_id=<pk>

    Pulls one Listing from our own database (internal data), geocodes its
    street address through Nominatim — a keyless public API — and returns
    how far that listing is from the UIUC campus. The external geocode
    (lat/lon) is only ever held in this request's local variables; it is
    never written to the database, so re-running this view always makes a
    fresh external call rather than reading a stale, stored result.

    The street address itself is private (same rule as everywhere else in
    this app — see listing_search()/InquiryLookupView): it is sent to the
    geocoder server-side to compute a distance, but it is never echoed back
    in the JSON response.
    """
    listing_id = request.GET.get('listing_id', '').strip()
    if not listing_id.isdigit():
        return JsonResponse({'error': 'Provide an existing listing via ?listing_id=<id>.'}, status=400)

    listing = get_object_or_404(Listing, pk=listing_id)
    full_address = f"{listing.street_address}, {listing.city}, {listing.state} {listing.zip_code}"

    try:
        geocode_response = requests.get(
            'https://nominatim.openstreetmap.org/search',
            params={'q': full_address, 'format': 'json', 'limit': 1},
            headers={'User-Agent': GEOCODER_USER_AGENT},
            timeout=5,
        )
        geocode_response.raise_for_status()
    except requests.RequestException as exc:
        return JsonResponse({'error': f'Could not reach the geocoding service: {exc}'}, status=502)

    geocode_results = geocode_response.json()
    if not geocode_results:
        return JsonResponse({'error': 'That listing\'s address could not be geocoded.'}, status=404)

    listing_lat = float(geocode_results[0]['lat'])
    listing_lon = float(geocode_results[0]['lon'])
    distance_miles = _haversine_miles(CAMPUS_LAT, CAMPUS_LON, listing_lat, listing_lon)

    return JsonResponse({
        'listing_id': listing.id,
        'title': listing.title,
        'building_name': listing.building_name,
        'monthly_rent': str(listing.monthly_rent),
        'distance_from_campus_miles': round(distance_miles, 2),
        'geocoder': 'nominatim.openstreetmap.org',
    })


@login_required
def listing_proximity_page(request):
    """HTML page: pick a listing, fetch listing_proximity() client-side, show the result."""
    context = {'listings': Listing.objects.select_related('lister')}
    return render(request, 'listings/listing_proximity.html', context)


# ---------------------------------------------------------------------------
# Part 3: CSV / JSON export + reports page
# ---------------------------------------------------------------------------

# Exports are public downloads, so street_address, lease_document and
# raw_whatsapp_text are deliberately left out (same privacy rule as the
# rest of the app: the address is only revealed after an accepted inquiry).
EXPORT_FIELDS = [
    'id', 'title', 'building_name', 'city', 'state', 'zip_code',
    'monthly_rent', 'utilities_included', 'bedrooms', 'bathrooms',
    'is_furnished', 'status', 'available_from', 'available_until',
    'lister', 'is_property_verified',
]


def _export_rows():
    """Listings ordered by id, as plain dicts of strings/bools/ints (shared by CSV and JSON)."""
    listings = Listing.objects.select_related('lister').order_by('id')
    return [
        {
            'id': l.id,
            'title': l.title,
            'building_name': l.building_name,
            'city': l.city,
            'state': l.state,
            'zip_code': l.zip_code,
            'monthly_rent': str(l.monthly_rent),
            'utilities_included': l.utilities_included,
            'bedrooms': l.bedrooms,
            'bathrooms': str(l.bathrooms),
            'is_furnished': l.is_furnished,
            'status': l.status,
            'available_from': l.available_from.isoformat(),
            'available_until': l.available_until.isoformat(),
            'lister': l.lister.username,
            'is_property_verified': l.is_property_verified,
        }
        for l in listings
    ]


def _export_filename(extension):
    """listings_YYYY-MM-DD_HH-MM.<ext>, in the project's local time zone."""
    return f"listings_{timezone.localtime():%Y-%m-%d_%H-%M}.{extension}"


@login_required
def export_listings_csv(request):
    """Download every listing as CSV: header row first, then one row per listing."""
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{_export_filename("csv")}"'
    writer = csv.DictWriter(response, fieldnames=EXPORT_FIELDS)
    writer.writeheader()
    writer.writerows(_export_rows())
    return response


@login_required
def export_listings_json(request):
    """Download every listing as pretty-printed JSON with generated_at / record_count metadata."""
    rows = _export_rows()
    response = JsonResponse(
        {
            'generated_at': timezone.now().isoformat(),
            'record_count': len(rows),
            'listings': rows,
        },
        json_dumps_params={'indent': 2},
    )
    response['Content-Disposition'] = f'attachment; filename="{_export_filename("json")}"'
    return response


@login_required
def listing_reports(request):
    """
    Reports page: totals line, two grouped summaries, and the export buttons.

    Both grouped summaries use conditional aggregation so "active vs all"
    comes from one query: Count('id') is every row in the group, and
    Count('id', filter=Q(...)) only counts rows matching the condition.
    """
    status_labels = dict(Listing.Status.choices)
    totals = {
        'listings': Listing.objects.count(),
        'inquiries': Inquiry.objects.count(),
        'listers': UnleasedUser.objects.filter(listings__isnull=False).distinct().count(),
        'avg_rent': Listing.objects.aggregate(avg=Avg('monthly_rent'))['avg'],
    }

    # Summary 1: listings per status (SQL GROUP BY), with average rent.
    by_status = [
        {**row, 'label': status_labels.get(row['status'], row['status'])}
        for row in (
            Listing.objects
            .values('status')
            .annotate(total=Count('id'), avg_rent=Avg('monthly_rent'))
            .order_by('-total', 'status')
        )
    ]

    # Summary 2: inquiries per listing, "active" (pending/accepted) vs all.
    inquiries_per_listing = (
        Listing.objects
        .annotate(
            all_inquiries=Count('inquiries'),
            active_inquiries=Count(
                'inquiries',
                filter=~Q(inquiries__status=Inquiry.Status.DECLINED),
            ),
        )
        .order_by('-all_inquiries', 'title')
    )

    context = {
        'totals': totals,
        'by_status': by_status,
        'inquiries_per_listing': inquiries_per_listing,
    }
    return render(request, 'listings/reports.html', context)


# ---------------------------------------------------------------------------
# A6 Part 2: AI listing assistant (local Hugging Face model + Gemini API)
# ---------------------------------------------------------------------------

@login_required
def ai_assistant(request):
    """
    Paste an informal sublease message; a local Hugging Face model extracts
    the listing fields, then the Gemini API writes a description from the
    validated fields. Nothing is saved here: the page only previews the result.
    The validated fields are kept in the session as a draft, so the user can
    click "Create listing from this" to open the listing form pre-filled,
    review it, and save it themselves (ListingCreateView).

    Guardrails live in listings/ai_local.py (input cleaning, output
    validation) and listings/ai_external.py (timeouts, fallback). The view
    adds POST + CSRF, login, and a per-user cooldown.
    """
    context = {'max_chars': settings.AI_MAX_MESSAGE_CHARS, 'message': ''}
    if request.method != 'POST':
        return render(request, 'listings/ai_assistant.html', context)

    started = time.perf_counter()
    raw = request.POST.get('message', '')
    context['message'] = raw[:settings.AI_MAX_MESSAGE_CHARS * 2]

    now = timezone.now().timestamp()
    wait = settings.AI_COOLDOWN_SECONDS - (now - request.session.get('ai_last_request', 0))
    if wait > 0:
        context['error'] = f'Please wait {int(wait) + 1} more second(s) before trying again.'
        _log_ai_request(request, started, AIRequestLog.Outcome.RATE_LIMITED, 429)
        return render(request, 'listings/ai_assistant.html', context, status=429)
    request.session['ai_last_request'] = now

    cleaned = ai_local.clean_message(raw)
    context['notes'] = cleaned.notes
    if len(cleaned.text) < 10:
        context['error'] = 'Please paste a sublease message of at least a few words.'
        _log_ai_request(request, started, AIRequestLog.Outcome.TOO_SHORT, 400, message_chars=len(cleaned.text))
        return render(request, 'listings/ai_assistant.html', context, status=400)

    if cleaned.suspicious:
        context['error'] = ('That message looks like it is trying to give the AI instructions, so it was not processed. '
                            'Paste only the sublease message itself.')
        _log_ai_request(request, started, AIRequestLog.Outcome.SUSPICIOUS, 400, message_chars=len(cleaned.text))
        return render(request, 'listings/ai_assistant.html', context, status=400)

    cold_start = not ai_local.model_is_loaded()
    local_started = time.perf_counter()
    try:
        reply = ai_local.run_local_model(cleaned.text)
    except ai_local.LocalModelUnavailable as exc:
        context['error'] = str(exc)
        _log_ai_request(request, started, AIRequestLog.Outcome.UNAVAILABLE, 503, message_chars=len(cleaned.text),
                        local_ms=(time.perf_counter() - local_started) * 1000, cold_start=cold_start)
        return render(request, 'listings/ai_assistant.html', context, status=503)
    local_ms = (time.perf_counter() - local_started) * 1000

    parsed = ai_local.parse_model_output(reply)
    if parsed is None:
        context['error'] = ('The model did not return readable JSON, so nothing was extracted. '
                            'Try rewording the message, or fill the listing in by hand.')
        _log_ai_request(request, started, AIRequestLog.Outcome.UNPARSEABLE, 422, message_chars=len(cleaned.text),
                        local_ms=local_ms, cold_start=cold_start)
        return render(request, 'listings/ai_assistant.html', context, status=422)

    fields, warnings = ai_local.validate_fields(parsed, cleaned.text)
    context['fields'] = [(name, fields[name]) for name in ai_local.FIELD_NAMES]
    context['warnings'] = warnings
    context['found_count'] = sum(1 for value in fields.values() if value is not None)
    gemini_started = time.perf_counter()
    context['description'] = ai_external.generate_description(fields)
    gemini_ms = (time.perf_counter() - gemini_started) * 1000

    # A10 analytics: which fields did the model fill in that validation then blanked?
    blanked = [name for name in ai_local.FIELD_NAMES
               if parsed.get(name) not in (None, '') and fields[name] is None]
    log = _log_ai_request(
        request, started, AIRequestLog.Outcome.SUCCESS, 200, message_chars=len(cleaned.text),
        local_ms=local_ms, gemini_ms=gemini_ms, cold_start=cold_start,
        found_count=context['found_count'], blanked=blanked, source=context['description'].source)

    # Keep a draft for "Create listing from this". Only the validated fields,
    # the suggested description and the cleaned message (phone numbers and
    # emails already masked) are stored, all as JSON-safe strings/numbers.
    draft_fields = {name: value for name, value in fields.items() if value is not None}
    if 'monthly_rent' in draft_fields:
        draft_fields['monthly_rent'] = format(draft_fields['monthly_rent'], 'g')   # 750.0 -> '750'
    request.session['ai_draft'] = {
        'fields': draft_fields,
        'description': context['description'].text,
        'message': cleaned.text,
        'log_id': log.pk if log else None,    # lets the dashboard count this preview as converted
    }
    return render(request, 'listings/ai_assistant.html', context)


def _log_ai_request(request, started, outcome, status, *, message_chars=0, local_ms=0, gemini_ms=0,
                    cold_start=False, found_count=None, blanked=None, source=''):
    """Write one AIRequestLog row (A10 dashboard). Logging must never break the page."""
    try:
        return AIRequestLog.objects.create(
            user=request.user if request.user.is_authenticated else None,
            outcome=outcome, status_code=status,
            total_ms=(time.perf_counter() - started) * 1000, local_ms=local_ms, gemini_ms=gemini_ms,
            cold_start=cold_start, message_chars=message_chars, found_count=found_count,
            blanked_fields=blanked or [], description_source=source,
        )
    except Exception:
        return None


# ---------------------------------------------------------------------------
# A9: basic listing CRUD (create / edit / delete / my listings)
# Viewing a listing already exists (ListingListView, ListingDetailView).
# ---------------------------------------------------------------------------

class OwnListingsMixin:
    """Limit the queryset to the logged-in user's own listings.

    Edit and delete look the listing up through this queryset, so another
    user's listing simply does not exist for them (404), and nobody can edit
    or delete a listing they do not own by guessing its id.
    """

    def get_queryset(self):
        return Listing.objects.filter(lister=self.request.user)


class ListingCreateView(LoginRequiredMixin, CreateView):
    """/listings/new/ : post a new listing. With ?from_ai=1 the form is
    pre-filled from the AI assistant's last result (stored in the session)."""
    model = Listing
    form_class = ListingForm
    template_name = 'listings/listing_form.html'

    def _ai_draft(self):
        source = self.request.POST if self.request.method == 'POST' else self.request.GET
        if source.get('from_ai') != '1':
            return None
        return self.request.session.get('ai_draft')

    def get_initial(self):
        initial = super().get_initial()
        draft = self._ai_draft()
        if draft:
            initial.update(draft.get('fields', {}))
            if draft.get('description'):
                initial['description'] = draft['description']
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['lister'] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['mode'] = 'create'
        context['from_ai'] = self._ai_draft() is not None
        return context

    def form_valid(self, form):
        form.instance.lister = self.request.user
        draft = self._ai_draft()
        if draft:
            form.instance.ai_parsed = True
            form.instance.raw_whatsapp_text = draft.get('message', '')
        response = super().form_valid(form)
        form.save_media(self.object)
        if draft:
            if draft.get('log_id'):
                AIRequestLog.objects.filter(pk=draft['log_id']).update(listing_created=True, listing=self.object)
            self.request.session.pop('ai_draft', None)
        return response


class ListingUpdateView(LoginRequiredMixin, OwnListingsMixin, UpdateView):
    """/listings/<pk>/edit/ : the owner edits their listing."""
    model = Listing
    form_class = ListingForm
    template_name = 'listings/listing_form.html'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['lister'] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['mode'] = 'edit'
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        form.save_media(self.object)
        return response


class ListingDeleteView(LoginRequiredMixin, OwnListingsMixin, DeleteView):
    """/listings/<pk>/delete/ : GET shows a confirmation page, POST deletes."""
    model = Listing
    template_name = 'listings/listing_confirm_delete.html'
    context_object_name = 'listing'
    success_url = reverse_lazy('listings:mine')


class MyListingsView(LoginRequiredMixin, OwnListingsMixin, ListView):
    """/listings/mine/ : the logged-in user's own listings, with edit/delete links."""
    model = Listing
    template_name = 'listings/my_listings.html'
    context_object_name = 'listings'

    def get_queryset(self):
        # pending_inquiries lets the page flag listings that are waiting for an answer.
        return super().get_queryset().annotate(
            pending_inquiries=Count('inquiries', filter=Q(inquiries__status=Inquiry.Status.PENDING)))


# ---------------------------------------------------------------------------
# A10 Part 2: AI analytics dashboard (reads AIRequestLog, see listings/ai_metrics.py)
# ---------------------------------------------------------------------------

def _metrics_source(request):
    source = request.GET.get('source', 'all')
    return source if source in ai_metrics.SOURCE_FILTERS else 'all'


@login_required
def ai_dashboard(request):
    """/listings/ai-dashboard/ : nine widgets (performance, behavior, cost) over the AI request log."""
    source = _metrics_source(request)
    return render(request, 'listings/ai_dashboard.html', {
        'metrics': ai_metrics.build_metrics(source),
        'source': source,
    })


@api_login_required
def ai_metrics_api(request):
    """/listings/api/ai-metrics/ : the same numbers as JSON (login required)."""
    return JsonResponse(ai_metrics.build_metrics(_metrics_source(request)))
