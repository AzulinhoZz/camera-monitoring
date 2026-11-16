import os

# Tests mock every Supabase call; these placeholders only satisfy module-level
# environment lookups so the suite runs without real credentials (e.g. in CI).
os.environ.setdefault("SUPABASE_URL", "https://test.supabase.co")
os.environ.setdefault("SUPABASE_SECRET_KEY", "test-secret-key")
os.environ.setdefault("SUPABASE_ANON_KEY", "test-anon-key")
os.environ.setdefault("MEDIAMTX_PUBLISH_SECRET", "test-publish-secret-0123456789abcdef")
os.environ.setdefault("HLS_BASE_URL", "http://10.0.2.2:8888")
os.environ.setdefault("ALLOW_PRIVATE_RTSP_HOSTS", "true")
