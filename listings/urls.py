from django.urls import path

from . import views

app_name = 'listings'

urlpatterns = [
    path('', views.ListingListView.as_view(), name='list'),   # /listings/  main browse page
    path('manual/', views.listing_manual, name='manual'),
    path('render/', views.listing_render, name='render'),
    path('cbv-base/', views.ListingBaseView.as_view(), name='cbv_base'),
    path('cbv-generic/', views.ListingListView.as_view(), name='cbv_generic'),
    path('search/', views.listing_search, name='search'),      # GET search (public, shareable)
    path('my-inquiries/', views.InquiryLookupView.as_view(), name='inquiries'),  # POST search (private)
    path('insights/', views.listing_insights, name='insights'),  # aggregations
    path('insights/chart.png', views.listing_status_chart, name='insights_chart'),  # matplotlib PNG
    path('api/', views.listing_api, name='api'),                  # JSON API (JsonResponse)
    path('api.txt', views.listing_api_text, name='api_text'),     # same data, HttpResponse/text
    path('api/by-status/', views.listing_api_by_status, name='api_by_status'),  # chart-ready JSON (bar chart)
    path('api/proximity/', views.listing_proximity, name='api_proximity'),      # external geocoding API (keyless)
    path('charts/', views.vega_charts, name='vega_charts'),        # two embedded Vega-Lite charts
    path('proximity/', views.listing_proximity_page, name='proximity'),  # HTML page calling api_proximity via fetch()
    path('reports/', views.listing_reports, name='reports'),                  # HTML report + export buttons
    path('export/listings.csv', views.export_listings_csv, name='export_csv'),   # CSV download
    path('export/listings.json', views.export_listings_json, name='export_json'),  # JSON download
    path('ai-assistant/', views.ai_assistant, name='ai_assistant'),  # A6: local LLM + Gemini API
    path('ai-dashboard/', views.ai_dashboard, name='ai_dashboard'),  # A10: AI analytics dashboard (login)
    path('api/ai-metrics/', views.ai_metrics_api, name='api_ai_metrics'),  # A10: dashboard numbers as JSON (login)
    path('new/', views.ListingCreateView.as_view(), name='create'),           # A9: post a listing (login)
    path('mine/', views.MyListingsView.as_view(), name='mine'),                 # A9: my listings (login)
    path('<int:pk>/edit/', views.ListingUpdateView.as_view(), name='update'),   # A9: owner only
    path('<int:pk>/delete/', views.ListingDeleteView.as_view(), name='delete'), # A9: owner only
    path('<int:pk>/inquiries/<int:inquiry_pk>/respond/', views.inquiry_respond, name='inquiry_respond'),  # lister accepts or declines (POST)
    path('inquiries/<int:inquiry_pk>/reply/', views.inquiry_reply, name='inquiry_reply'),  # seeker or lister adds a message (POST)
    path('<int:pk>/', views.ListingDetailView.as_view(), name='detail'),  # GET show + POST inquire
]
