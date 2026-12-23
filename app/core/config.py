from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    app_name: str = "BlackCat API"
    api_prefix: str = "/api"
    app_host: str = "127.0.0.1"
    app_port: int = 9456
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:5174",
        "https://blackcathostal.com",
        "https://www.blackcathostal.com",
        "https://admin.blackcathostal.com",
        "https://blackcathostal-admin-frontend.web.app",
        "https://blackcathostal-admin-frontend.firebaseapp.com",
        "https://www.tripadvisor.cl",
        "https://www.tripadvisor.com",
        "https://tripadvisor.cl",
        "https://tripadvisor.com",
    ]
    database_url: str
    secret_key: str = "blackcat-dev-secret-change-me"
    access_token_expire_minutes: int = 60 * 12
    contact_inbox_email: str = "reservas@blackcathostal.com"
    complaint_inbox_email: str = "admin@blackcathostal.com"
    admin_email: str = "admin@blackcathostal.com"
    admin_password: str = "admin123"
    admin_full_name: str = "Administrator"
    admin_role_name: str = "Administrador"
    uploads_dir: Path = BASE_DIR / "uploads"
    recaptcha_secret_key: str = ""
    recaptcha_min_score: float = 0.5
    recaptcha_allowed_hosts: list[str] = [
        "localhost",
        "127.0.0.1",
        "blackcathostal.com",
        "www.blackcathostal.com",
    ]
    google_places_api_key: str = ""
    bitly_access_token: str = ""
    google_place_id: str = ""
    google_place_query: str = "Black Cat Hostal Boutique Compañía de Jesús 1921 Santiago Chile"
    google_reviews_cache_seconds: int = 1800
    google_photos_url: str = (
        "https://www.google.com/maps/place/HOSTAL+BOUTIQUE+BLACK+CAT/"
        "@-33.4397308,-70.6637911,17z/data=!4m9!3m8!1s0x9662c5b8477cf75b:0x9bc2ca30f81b6eff"
        "!5m2!4m1!1i2!8m2!3d-33.4397308!4d-70.6637911!16s%2Fg%2F11h190x96c"
    )
    google_photos_cache_seconds: int = 1800
    sernatur_attractions_api_url: str = (
        "https://ideserver.sma.gob.cl/arcgis/rest/services/IDE/Otros/MapServer/0/query"
    )
    sernatur_network_api_url: str = (
        "https://services1.arcgis.com/PRbPsCbRWXrN5OXD/ArcGIS/rest/services/"
        "Red_de_Turismo_SERNATUR_Chile/FeatureServer/1/query"
    )
    chile_open_data_api_url: str = "https://datos.gob.cl/api/3/action/package_search"
    chile_open_data_query: str = "turismo OR cultura OR eventos"
    ticketmaster_events_api_url: str = (
        "https://app.ticketmaster.com/discovery/v2/events.json"
    )
    ticketmaster_api_key: str = ""
    bandsintown_api_url: str = "https://rest.bandsintown.com"
    bandsintown_app_id: str = ""
    bandsintown_artists: list[str] = []
    songkick_events_api_url: str = "https://api.songkick.com/api/3.0/events.json"
    songkick_api_key: str = ""
    songkick_location: str = "geo:-33.4489,-70.6693"
    openstreetmap_overpass_api_url: str = "https://overpass-api.de/api/interpreter"
    open_meteo_api_url: str = "https://api.open-meteo.com/v1/forecast"
    ai_api_city: str = "Santiago"
    ai_api_latitude: float = -33.4489
    ai_api_longitude: float = -70.6693
    ai_api_radius_meters: int = 25_000
    ai_api_max_records: int = 20
    ai_api_max_artists: int = 5
    tripadvisor_location_url: str = (
        "https://www.tripadvisor.cl/Hotel_Review-g294305-d18941046-Reviews-"
        "Hostal_Boutique_Black_Cat-Santiago_Santiago_Metropolitan_Region.html"
    )
    tripadvisor_photos_url: str = (
        "https://www.tripadvisor.cl/Hotel_Review-g294305-d18941046-Reviews-"
        "Hostal_Boutique_Black_Cat-Santiago_Santiago_Metropolitan_Region.html"
        "#/media/18941046/?type=TRAVELER&albumid=107&category=107"
    )
    tripadvisor_location_id: str = "18941046"
    tripadvisor_api_key: str = ""
    tripadvisor_reviews_cache_seconds: int = 1800
    tripadvisor_photos_cache_seconds: int = 1800
    public_site_url: str = "https://blackcathostal.com"
    public_api_base_url: str = "https://api.blackcathostal.com/api"
    tax_documents_lookback_months: int = 12
    reddit_client_id: str = ""
    reddit_client_secret: str = ""
    reddit_username: str = ""
    reddit_password: str = ""
    reddit_user_agent: str = "BlackCatHostalAdmin/1.0 (by /u/BlackCatHostal)"
    reddit_default_subreddit: str = "Chile"
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_redirect_uri: str = "http://127.0.0.1:9456/api/instagram/callback"
    instagram_admin_redirect: str = "http://localhost:5174/settings/instagram-knowledge"
    meta_webhook_verify_token: str = "blackcat-ig-verify"
    graph_api_version: str = "v21.0"
    # WhatsApp Cloud API (post-checkout Google review invites). Empty phone/token = not ready.
    whatsapp_cloud_app_id: str = ""
    whatsapp_cloud_waba_id: str = ""
    whatsapp_cloud_phone_number_id: str = ""
    whatsapp_cloud_access_token: str = ""
    # Inbound WhatsApp bot (webhook → DeepSeek). Comma-separated E.164 phones, digits ok.
    whatsapp_auto_reply_enabled: bool = True
    whatsapp_bot_allowlist: str = "56976357193,56940906403"
    # Hours CatBot stays silent on a chat after a human replied (admin or phone app).
    whatsapp_human_takeover_hours: int = 12
    instagram_auto_reply_enabled: bool = True
    # Hold bot replies when a DM guest exceeds this follower count; email staff.
    instagram_influencer_min_followers: int = 20000
    instagram_influencer_notify_email: str = "aaballay@blackcathostal.com"
    admin_public_url: str = "https://admin.blackcathostal.com"
    deepseek_api_key: str = ""
    openai_api_key: str = ""
    openai_transcription_model: str = "whisper-1"
    whatsapp_transcribe_audio: bool = True
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_timeout_seconds: float = 45.0
    deepseek_max_input_tokens: int = 8000
    deepseek_max_output_tokens: int = 3000
    deepseek_article_max_words: int = 700
    deepseek_daily_budget_usd: float = 5.0
    deepseek_max_sources: int = 6
    deepseek_source_char_limit: int = 4000
    deepseek_source_timeout_seconds: float = 15.0
    deepseek_source_max_bytes: int = 1_000_000
    deepseek_image_max_bytes: int = 3_000_000
    image_search_api_url: str = "https://commons.wikimedia.org/w/api.php"
    ai_image_min_year: int = 2018
    deepseek_pricing_mode: str = "peak"
    deepseek_cache_hit_price_per_million: float = 0.014
    deepseek_cache_miss_price_per_million: float = 0.44
    deepseek_output_price_per_million: float = 1.32
    deepseek_offpeak_cache_hit_price_per_million: float = 0.007
    deepseek_offpeak_cache_miss_price_per_million: float = 0.22
    deepseek_offpeak_output_price_per_million: float = 0.66
    # FNSrooms Motor (channel / booking engine) — Basic Auth + POST JSON
    fns_channel_id: str = ""
    fns_channel_user: str = ""
    fns_channel_password: str = ""
    fns_motor_base_url: str = "https://admin.fnsbooking.com"
    fns_hotel_id: str = ""
    fns_motor_availability_path: str = (
        "/recieveNotifications/ota/2.1/search_availability_json.php"
    )
    # FNSrooms PMS API service (not the web portal login)
    fns_pms_id: str = ""
    fns_pms_user: str = ""
    fns_pms_password: str = ""
    fns_pms_base_url: str = "https://adminchile1.fnsmanager.com"
    fns_hotel_pms_id: str = ""
    # FNSrooms web extranet (scraping / session login) — not the PMS API Basic Auth user
    fns_web_user: str = ""
    fns_web_password: str = ""
    fns_web_base_url: str = "https://adminchile1.fnsmanager.com"
    # Off until GuardarReserva persists real stay dates (avoid 00/00/0000 stubs).
    fns_web_booking_enabled: bool = False
    fns_imap_host: str = "imap.gmail.com"
    fns_imap_port: int = 993
    fns_imap_user: str = ""
    fns_imap_password: str = ""
    # FNSrooms Maestros (tipo de cambio) — https://ms.fnsmanager.com/api-doc/pms/#/Datos%20Maestros/Maestros_Cambio
    fns_ms_base_url: str = "https://ms.fnsmanager.com"
    fns_central_id: str = ""
    fns_ms_user: str = ""
    fns_ms_password: str = ""
    # Currency IDs in Maestros_Cambio: 2=USD, 4=CLP
    fns_currency_usd_id: int = 2
    fns_currency_clp_id: int = 4
    # Pilot allowlists for live FNS booking via IG/FB agents (comma-separated handles).
    fns_booking_ig_allowlist: str = "emkrypted"
    fns_booking_fb_allowlist: str = ""
    # WhatsApp phones (digits, e.g. 56976357193) allowed to use FNS booking tools.
    fns_booking_wa_allowlist: str = "56976357193,56940906403"
    # Optional hard override CLP per 1 USD (0 = auto: FNS Maestros_Cambio, then public FX).
    fns_usd_clp_rate: float = 0.0
    # Billing portal (facturacion.cl) DTE API — BILLING_PORTAL_ENV=des|prod
    # Legacy FACTURACION_* env names still accepted.
    billing_portal_env: str = Field(
        default="des",
        validation_alias=AliasChoices("BILLING_PORTAL_ENV", "FACTURACION_ENV"),
    )
    billing_portal_base_url: str = Field(
        default="https://rest.facturacion.cl",
        validation_alias=AliasChoices("BILLING_PORTAL_BASE_URL", "FACTURACION_BASE_URL"),
    )
    billing_portal_user: str = Field(
        default="",
        validation_alias=AliasChoices("BILLING_PORTAL_USER", "FACTURACION_USER"),
    )
    billing_portal_prod_rut: str = Field(
        default="",
        validation_alias=AliasChoices("BILLING_PORTAL_PROD_RUT", "FACTURACION_PROD_RUT"),
    )
    billing_portal_prod_password: str = Field(
        default="",
        validation_alias=AliasChoices(
            "BILLING_PORTAL_PROD_PASSWORD",
            "FACTURACION_PROD_CLAVE",
            "FACTURACION_PROD_PASSWORD",
        ),
    )
    billing_portal_des_rut: str = Field(
        default="",
        validation_alias=AliasChoices("BILLING_PORTAL_DES_RUT", "FACTURACION_DES_RUT"),
    )
    billing_portal_des_password: str = Field(
        default="",
        validation_alias=AliasChoices(
            "BILLING_PORTAL_DES_PASSWORD",
            "FACTURACION_DES_CLAVE",
            "FACTURACION_DES_PASSWORD",
        ),
    )
    billing_portal_web_test_url: str = Field(
        default="https://www.facturacion.cl/plano/",
        validation_alias=AliasChoices(
            "BILLING_PORTAL_WEB_TEST_URL",
            "FACTURACION_WEB_TEST_URL",
        ),
    )
    billing_portal_web_test_user: str = Field(
        default="",
        validation_alias=AliasChoices(
            "BILLING_PORTAL_WEB_TEST_USER",
            "FACTURACION_WEB_TEST_USER",
        ),
    )
    billing_portal_web_test_password: str = Field(
        default="",
        validation_alias=AliasChoices(
            "BILLING_PORTAL_WEB_TEST_PASSWORD",
            "FACTURACION_WEB_TEST_CLAVE",
            "FACTURACION_WEB_TEST_PASSWORD",
        ),
    )
    # Real web portal (purchase ledger / received tax documents)
    billing_portal_web_company: str = Field(
        default="",
        validation_alias=AliasChoices(
            "BILLING_PORTAL_WEB_COMPANY",
            "FACTURACION_WEB_EMPRESA",
            "FACTURACION_WEB_COMPANY",
        ),
    )
    billing_portal_web_user: str = Field(
        default="",
        validation_alias=AliasChoices("BILLING_PORTAL_WEB_USER", "FACTURACION_WEB_USER"),
    )
    billing_portal_web_password: str = Field(
        default="",
        validation_alias=AliasChoices(
            "BILLING_PORTAL_WEB_PASSWORD",
            "FACTURACION_WEB_CLAVE",
            "FACTURACION_WEB_PASSWORD",
        ),
    )

    @property
    def billing_portal_is_prod(self) -> bool:
        return str(self.billing_portal_env or "").strip().lower() in {
            "prod",
            "production",
            "prd",
        }

    @property
    def billing_portal_rut(self) -> str:
        return (
            self.billing_portal_prod_rut
            if self.billing_portal_is_prod
            else self.billing_portal_des_rut
        )

    @property
    def billing_portal_password(self) -> str:
        return (
            self.billing_portal_prod_password
            if self.billing_portal_is_prod
            else self.billing_portal_des_password
        )

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
settings.uploads_dir.mkdir(parents=True, exist_ok=True)
(settings.uploads_dir / "sliders").mkdir(parents=True, exist_ok=True)
(settings.uploads_dir / "media").mkdir(parents=True, exist_ok=True)
(settings.uploads_dir / "posts").mkdir(parents=True, exist_ok=True)
(settings.uploads_dir / "campaigns").mkdir(parents=True, exist_ok=True)
(settings.uploads_dir / "signatures").mkdir(parents=True, exist_ok=True)
(settings.uploads_dir / "complaints").mkdir(parents=True, exist_ok=True)
(settings.uploads_dir / "rooms").mkdir(parents=True, exist_ok=True)
