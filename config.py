import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / '.env')

class Config:
    # Secret key for sessions
    SECRET_KEY = os.environ.get('SECRET_KEY') or os.urandom(32)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = False
    PERMANENT_SESSION_LIFETIME = 2700
    
    # Database configuration
    DB_HOST = 'localhost'
    DB_PORT = 3307
    DB_USER = 'root'
    DB_PASSWORD = ''
    DB_NAME = 'kasir_pos'
    
    # MySQL connection string
    MYSQL_HOST = DB_HOST
    MYSQL_PORT = DB_PORT
    MYSQL_USER = DB_USER
    MYSQL_PASSWORD = DB_PASSWORD
    MYSQL_DB = DB_NAME
    
    # Application settings
    ITEMS_PER_PAGE = 10
    LOW_STOCK_THRESHOLD = 10
    MAIL_SERVER = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', '587'))
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', 'true').lower() in {
        '1', 'true', 'yes', 'on'
    }
    MAIL_USE_SSL = os.environ.get('MAIL_USE_SSL', 'false').lower() in {
        '1', 'true', 'yes', 'on'
    }
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', 'sicatatin@gmail.com')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER') or MAIL_USERNAME
    MAIL_TIMEOUT = int(os.environ.get('MAIL_TIMEOUT', '10'))
    PAYMENT_REMINDER_INTERVAL_SECONDS = int(
        os.environ.get('PAYMENT_REMINDER_INTERVAL_SECONDS', '1800')
    )
    PAYMENT_REMINDER_SCHEDULER_ENABLED = os.environ.get(
        'PAYMENT_REMINDER_SCHEDULER_ENABLED', 'true'
    ).lower() in {'1', 'true', 'yes', 'on'}
    # Override this environment variable with the shop's accepted payment details.
    SUBSCRIPTION_PAYMENT_INSTRUCTIONS = os.environ.get(
        'SUBSCRIPTION_PAYMENT_INSTRUCTIONS',
        'Silakan hubungi administrator untuk mendapatkan informasi pembayaran.'
    )
    # Override this with the website owner's Indonesian WhatsApp number.
    SUBSCRIPTION_ADMIN_WHATSAPP = os.environ.get(
        'SUBSCRIPTION_ADMIN_WHATSAPP',
        '6285934865713'
    )
    
    # Upload settings
    UPLOAD_FOLDER = 'static/uploads'
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16MB max
    
    # Barcode scanner settings
    SCANNER_WIDTH = 640
    SCANNER_HEIGHT = 480

class DevelopmentConfig(Config):
    DEBUG = True

class ProductionConfig(Config):
    DEBUG = False
    SESSION_COOKIE_SECURE = True

config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'default': DevelopmentConfig
}
