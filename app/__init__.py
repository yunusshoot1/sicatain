from flask import Flask, request, session
from config import config
import mysql.connector
from mysql.connector import Error

def create_app(config_name='default'):
    app = Flask(__name__, template_folder='../templates', static_folder='../static')
    app.config.from_object(config[config_name])

    @app.template_filter('id_number')
    def format_indonesian_number(value):
        try:
            return f"{float(value or 0):,.0f}".replace(',', '.')
        except (TypeError, ValueError):
            return '0'
    
    # Initialize database
    init_database(app)
    
    # Register blueprints
    from app.routes import main_bp
    app.register_blueprint(main_bp)

    from app.utils import get_account_owner_id, get_store_settings

    @app.after_request
    def record_admin_activity(response):
        actor_id = session.get('user_id')
        role = session.get('role')
        if (not actor_id or role not in {'admin', 'kasir'} or request.method != 'POST'
                or response.status_code >= 400
                or request.endpoint in {'main.login', 'main.logout'}):
            return response
        connection = get_db_connection()
        if not connection:
            return response
        cursor = None
        try:
            cursor = connection.cursor()
            owner_id = get_account_owner_id(actor_id)
            action = request.form.get('action') or request.endpoint or 'perubahan'
            action = str(action)[:120]
            cursor.execute(
                """INSERT INTO activity_logs
                   (owner_id,user_id,user_name,user_role,action,details)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (owner_id, actor_id, session.get('nama_lengkap'), role,
                 action, str(request.endpoint or '')[:255])
            )
            connection.commit()
        except Exception:
            app.logger.exception('Aktivitas admin gagal dicatat.')
        finally:
            if cursor:
                cursor.close()
            connection.close()
        return response

    @app.context_processor
    def inject_store_settings():
        user_id = session.get('user_id')
        if not user_id:
            return {}
        owner_id = get_account_owner_id(user_id)
        return {'current_store_settings': get_store_settings(owner_id)}
    
    from app.payment_reminders import start_subscription_reminder_scheduler
    start_subscription_reminder_scheduler(app)

    return app

def get_db_connection():
    """Create and return a database connection"""
    try:
        connection = mysql.connector.connect(
            host='localhost',
            port=3307,
            user='root',
            password='',
            connection_timeout=5,
            database='kasir_pos'
        )
        return connection
    except Error as e:
        print(f"Error connecting to MySQL: {e}")
        return None

def ensure_id_primary_key(cursor, table_name):
    cursor.execute(f"SHOW INDEX FROM `{table_name}` WHERE Key_name = 'PRIMARY'")
    # A composite primary key returns one row per indexed column. Consume the
    # complete result before reusing this cursor for SHOW COLUMNS.
    has_primary_key = bool(cursor.fetchall())
    cursor.execute(f"SHOW COLUMNS FROM `{table_name}` LIKE 'id'")
    id_column = cursor.fetchone()
    if id_column is None:
        raise RuntimeError(f"Cannot initialize {table_name}: id column is missing.")

    id_extra = id_column.get('Extra', '') if isinstance(id_column, dict) else id_column[5]
    if has_primary_key and 'auto_increment' in id_extra.lower():
        return

    cursor.execute(
        f"SELECT COUNT(*) AS row_count, COUNT(id) AS non_null_id_count, "
        f"COUNT(DISTINCT id) AS distinct_id_count FROM `{table_name}`"
    )
    counts = cursor.fetchone()
    if isinstance(counts, dict):
        row_count = counts['row_count']
        non_null_id_count = counts['non_null_id_count']
        distinct_id_count = counts['distinct_id_count']
    else:
        row_count, non_null_id_count, distinct_id_count = counts
    if row_count != non_null_id_count or row_count != distinct_id_count:
        raise RuntimeError(
            f"Cannot add the {table_name}.id primary key because existing IDs are null or duplicated."
        )

    alter_sql = f"ALTER TABLE `{table_name}` MODIFY id INT NOT NULL AUTO_INCREMENT"
    if not has_primary_key:
        alter_sql += ", ADD PRIMARY KEY (id)"
    cursor.execute(alter_sql)

def init_database(app):
    """Initialize database and create tables if not exist"""
    try:
        # First connect without database to create it
        connection = mysql.connector.connect(
            host='localhost',
            port=3307,
            user='root',
            password='',
            connection_timeout=5
        )
        cursor = connection.cursor()
        
        # Create database if not exists
        cursor.execute("CREATE DATABASE IF NOT EXISTS kasir_pos")
        cursor.close()
        connection.close()
        
        # Now connect to the database and create tables
        connection = mysql.connector.connect(
            host='localhost',
            port=3307,
            user='root',
            password='',
            connection_timeout=5,
            database='kasir_pos'
        )
        cursor = connection.cursor()
        
        # Create users table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INT AUTO_INCREMENT PRIMARY KEY,
                username VARCHAR(50) UNIQUE NOT NULL,
                password VARCHAR(255) NOT NULL,
                nama_lengkap VARCHAR(100) NOT NULL,
                role ENUM('admin', 'kasir') NOT NULL,
                owner_id INT DEFAULT NULL,
                profile_photo VARCHAR(255) DEFAULT NULL,
                must_change_credentials TINYINT(1) NOT NULL DEFAULT 0,
                deleted_at DATETIME DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("SHOW COLUMNS FROM users LIKE 'role'")
        role_column = cursor.fetchone()
        role_type = role_column['Type'] if isinstance(role_column, dict) else role_column[1]
        if not all(f"'{role}'" in role_type for role in ('umkm', 'web_admin')):
            cursor.execute(
                "ALTER TABLE users MODIFY role ENUM('admin', 'kasir', 'umkm', 'web_admin') NOT NULL"
            )
        ensure_id_primary_key(cursor, 'users')
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS role_permissions (
                role VARCHAR(50) NOT NULL,
                permission_key VARCHAR(100) NOT NULL,
                is_allowed TINYINT(1) NOT NULL DEFAULT 1,
                updated_by INT DEFAULT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                PRIMARY KEY (role, permission_key)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_permissions (
                user_id INT NOT NULL,
                permission_key VARCHAR(100) NOT NULL,
                is_allowed TINYINT(1) NOT NULL DEFAULT 1,
                updated_by INT DEFAULT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, permission_key)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                owner_id INT NOT NULL PRIMARY KEY,
                whatsapp_phone VARCHAR(20) DEFAULT NULL,
                reminder_email VARCHAR(254) DEFAULT NULL,
                started_on DATE NOT NULL,
                due_on DATE NOT NULL,
                amount DECIMAL(12,2) NOT NULL,
                payment_status ENUM('unpaid', 'paid') NOT NULL DEFAULT 'unpaid',
                period_days INT NOT NULL DEFAULT 30,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                INDEX idx_subscriptions_due_on (due_on)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS subscription_renewals (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                payment_reference VARCHAR(100) NOT NULL,
                confirmed_on DATE NOT NULL,
                period_days INT NOT NULL,
                amount DECIMAL(12,2) NOT NULL,
                old_due_on DATE DEFAULT NULL,
                new_due_on DATE NOT NULL,
                confirmed_by INT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_subscription_payment_reference (payment_reference),
                INDEX idx_subscription_renewal_owner (owner_id, confirmed_on, id)
            )
        """)
        cursor.execute("SHOW COLUMNS FROM subscriptions LIKE 'reminder_email'")
        if cursor.fetchone() is None:
            cursor.execute(
                "ALTER TABLE subscriptions ADD COLUMN reminder_email VARCHAR(254) DEFAULT NULL"
            )
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS subscription_reminder_logs (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                due_on DATE NOT NULL,
                reminder_type VARCHAR(40) NOT NULL,
                recipient_email VARCHAR(254) NOT NULL,
                status ENUM('sending', 'sent', 'failed') NOT NULL,
                attempt_count INT NOT NULL DEFAULT 0,
                last_error TEXT DEFAULT NULL,
                next_attempt_at DATETIME DEFAULT NULL,
                sent_at DATETIME DEFAULT NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                    ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uq_subscription_reminder (owner_id, due_on, reminder_type),
                INDEX idx_subscription_reminder_retry (status, next_attempt_at),
                INDEX idx_subscription_reminder_owner (owner_id, created_at)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS subscription_email_logs (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                due_on DATE NOT NULL,
                notification_type VARCHAR(40) NOT NULL,
                event_key VARCHAR(120) NOT NULL,
                recipient_email VARCHAR(254) NOT NULL,
                email_payload LONGTEXT NOT NULL,
                status ENUM('sending', 'sent', 'failed') NOT NULL,
                attempt_count INT NOT NULL DEFAULT 0,
                last_error TEXT DEFAULT NULL,
                next_attempt_at DATETIME DEFAULT NULL,
                sent_at DATETIME DEFAULT NULL,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                    ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uq_subscription_email_event (event_key),
                INDEX idx_subscription_email_owner (owner_id, created_at),
                INDEX idx_subscription_email_retry (status, next_attempt_at)
            )
        """)
        cursor.execute("SHOW COLUMNS FROM users LIKE 'owner_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE users ADD COLUMN owner_id INT DEFAULT NULL")
        cursor.execute("SHOW COLUMNS FROM users LIKE 'profile_photo'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE users ADD COLUMN profile_photo VARCHAR(255) DEFAULT NULL")
        cursor.execute("SHOW COLUMNS FROM users LIKE 'must_change_credentials'")
        if cursor.fetchone() is None:
            cursor.execute(
                "ALTER TABLE users ADD COLUMN must_change_credentials TINYINT(1) NOT NULL DEFAULT 0"
            )
        cursor.execute("SHOW COLUMNS FROM users LIKE 'deleted_at'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE users ADD COLUMN deleted_at DATETIME DEFAULT NULL")
        cursor.execute("SHOW COLUMNS FROM users LIKE 'pos_owner_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE users ADD COLUMN pos_owner_id INT DEFAULT NULL")
        cursor.execute("SHOW INDEX FROM users WHERE Key_name = 'uq_users_pos_owner_id'")
        if not cursor.fetchall():
            cursor.execute("ALTER TABLE users ADD UNIQUE KEY uq_users_pos_owner_id (pos_owner_id)")
        cursor.execute("UPDATE users SET owner_id = id WHERE role = 'admin' AND owner_id IS NULL")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS umkm_accounts (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                account_code VARCHAR(20) NOT NULL,
                account_name VARCHAR(150) NOT NULL,
                account_type ENUM('aset', 'kewajiban', 'ekuitas', 'pendapatan', 'beban') NOT NULL,
                normal_balance ENUM('debit', 'kredit') NOT NULL,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_umkm_account_code (owner_id, account_code),
                INDEX idx_umkm_account_type (owner_id, account_type)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS umkm_journals (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                journal_date DATE NOT NULL,
                reference VARCHAR(50) DEFAULT NULL,
                description VARCHAR(255) NOT NULL,
                journal_type ENUM('saldo_awal', 'umum', 'penyesuaian') NOT NULL DEFAULT 'umum',
                cash_flow_category ENUM('operasional', 'investasi', 'pendanaan', 'nonkas') NOT NULL DEFAULT 'operasional',
                source_type ENUM('manual', 'piutang', 'hutang', 'kasir', 'kasir_harian', 'kasir_penyesuaian', 'pembelian', 'retur_pembelian', 'kas_masuk', 'kas_keluar', 'saldo_awal', 'retur_penjualan') NOT NULL DEFAULT 'manual',
                source_id INT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_umkm_journal_owner_date (owner_id, journal_date, id)
            )
        """)
        source_type_values = (
            'manual', 'piutang', 'hutang', 'kasir', 'kasir_harian',
            'kasir_penyesuaian', 'pembelian', 'retur_pembelian',
            'kas_masuk', 'kas_keluar', 'saldo_awal', 'retur_penjualan',
        )
        source_type_enum = (
            "ENUM('manual', 'piutang', 'hutang', 'kasir', 'kasir_harian', "
            "'kasir_penyesuaian', 'pembelian', 'retur_pembelian', "
            "'kas_masuk', 'kas_keluar', 'saldo_awal', 'retur_penjualan')"
        )
        cursor.execute("SHOW COLUMNS FROM umkm_journals LIKE 'source_type'")
        if cursor.fetchone() is None:
            cursor.execute(
                "ALTER TABLE umkm_journals ADD COLUMN source_type "
                f"{source_type_enum} NOT NULL DEFAULT 'manual'"
            )
        else:
            cursor.execute("SHOW COLUMNS FROM umkm_journals LIKE 'source_type'")
            source_type_column = cursor.fetchone()
            if isinstance(source_type_column, dict):
                source_type_definition = str(source_type_column.get('Type', ''))
            else:
                source_type_definition = str(
                    source_type_column[1] if source_type_column else ''
                )
            if any(
                f"'{value}'" not in source_type_definition
                for value in source_type_values
            ):
                cursor.execute(
                    "ALTER TABLE umkm_journals MODIFY source_type "
                    f"{source_type_enum} NOT NULL DEFAULT 'manual'"
                )
        cursor.execute("SHOW COLUMNS FROM umkm_journals LIKE 'source_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE umkm_journals ADD COLUMN source_id INT DEFAULT NULL")
        cursor.execute("SHOW INDEX FROM umkm_journals WHERE Key_name = 'uq_umkm_journal_source'")
        if not cursor.fetchall():
            cursor.execute(
                "ALTER TABLE umkm_journals ADD UNIQUE KEY uq_umkm_journal_source "
                "(owner_id, source_type, source_id)"
            )
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS umkm_journal_lines (
                id INT AUTO_INCREMENT PRIMARY KEY,
                journal_id INT NOT NULL,
                account_id INT NOT NULL,
                debit DECIMAL(15, 2) NOT NULL DEFAULT 0,
                credit DECIMAL(15, 2) NOT NULL DEFAULT 0,
                INDEX idx_umkm_line_account (account_id),
                CONSTRAINT fk_umkm_line_journal FOREIGN KEY (journal_id)
                    REFERENCES umkm_journals(id) ON DELETE CASCADE,
                CONSTRAINT fk_umkm_line_account FOREIGN KEY (account_id)
                    REFERENCES umkm_accounts(id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS umkm_parties (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                party_type ENUM('customer', 'supplier') NOT NULL,
                name VARCHAR(150) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_umkm_party_name (owner_id, party_type, name),
                INDEX idx_umkm_party_owner_type (owner_id, party_type, id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS umkm_subledger_entries (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                party_id INT NOT NULL,
                transaction_type ENUM('invoice', 'payment') NOT NULL,
                entry_date DATE NOT NULL,
                reference VARCHAR(50) DEFAULT NULL,
                description VARCHAR(255) NOT NULL,
                amount DECIMAL(15, 2) NOT NULL,
                journal_id INT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_umkm_subledger_journal (journal_id),
                INDEX idx_umkm_subledger_party_date (owner_id, party_id, entry_date, id),
                CONSTRAINT fk_umkm_subledger_party FOREIGN KEY (party_id)
                    REFERENCES umkm_parties(id),
                CONSTRAINT fk_umkm_subledger_journal FOREIGN KEY (journal_id)
                    REFERENCES umkm_journals(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS member (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                nama VARCHAR(150) NOT NULL,
                telepon VARCHAR(30) NOT NULL,
                email VARCHAR(150) DEFAULT NULL,
                alamat TEXT,
                diskon_persen DECIMAL(5, 2) NOT NULL DEFAULT 0,
                aktif TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                INDEX idx_member_owner_nama (owner_id, nama),
                INDEX idx_member_owner_telepon (owner_id, telepon)
            )
        """)
        
        # Create kategori table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS kategori (
                id INT AUTO_INCREMENT PRIMARY KEY,
                nama_kategori VARCHAR(100) NOT NULL,
                deskripsi TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            )
        """)
        ensure_id_primary_key(cursor, 'kategori')
        cursor.execute("SHOW COLUMNS FROM kategori LIKE 'user_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE kategori ADD COLUMN user_id INT DEFAULT NULL")
        
        # Create barang table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS barang (
                id INT AUTO_INCREMENT PRIMARY KEY,
                kode_barang VARCHAR(50) UNIQUE NOT NULL,
                nama_barang VARCHAR(200) NOT NULL,
                kategori_id INT NOT NULL,
                harga_beli DECIMAL(12, 2) NOT NULL,
                harga_jual DECIMAL(12, 2) NOT NULL,
                stok INT DEFAULT 0,
                barcode VARCHAR(100),
                deskripsi TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                FOREIGN KEY (kategori_id) REFERENCES kategori(id)
            )
        """)
        ensure_id_primary_key(cursor, 'barang')
        cursor.execute("SHOW COLUMNS FROM barang LIKE 'user_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE barang ADD COLUMN user_id INT DEFAULT NULL")
        cursor.execute("SHOW COLUMNS FROM barang LIKE 'is_active'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE barang ADD COLUMN is_active TINYINT(1) NOT NULL DEFAULT 1")

        # Product codes belong to each admin's catalog, not to the whole database.
        # Replace the old global unique index so two admins can use the same code.
        try:
            cursor.execute("ALTER TABLE barang DROP INDEX kode_barang")
        except Error:
            pass
        try:
            cursor.execute("ALTER TABLE barang ADD UNIQUE KEY uq_barang_user_kode (user_id, kode_barang)")
        except Error:
            pass
        cursor.execute("SHOW INDEX FROM barang WHERE Key_name = 'idx_barang_user_barcode'")
        if not cursor.fetchall():
            cursor.execute("ALTER TABLE barang ADD INDEX idx_barang_user_barcode (user_id, barcode)")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS stock_mutations (
                id BIGINT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                barang_id INT DEFAULT NULL,
                nama_barang VARCHAR(200) NOT NULL,
                kode_barang VARCHAR(50) DEFAULT NULL,
                mutation_type VARCHAR(40) NOT NULL,
                quantity_in INT NOT NULL DEFAULT 0,
                quantity_out INT NOT NULL DEFAULT 0,
                stock_before INT NOT NULL,
                stock_after INT NOT NULL,
                reason VARCHAR(255) NOT NULL,
                reference_code VARCHAR(100) DEFAULT NULL,
                user_id INT DEFAULT NULL,
                user_name VARCHAR(150) NOT NULL DEFAULT 'Sistem',
                user_role VARCHAR(30) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_stock_mutations_owner_created (owner_id, created_at, id),
                INDEX idx_stock_mutations_product_created
                    (owner_id, barang_id, created_at, id),
                CONSTRAINT fk_stock_mutations_barang FOREIGN KEY (barang_id)
                    REFERENCES barang(id) ON DELETE SET NULL,
                CONSTRAINT fk_stock_mutations_user FOREIGN KEY (user_id)
                    REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS stock_mutation_migrations (
                migration_key VARCHAR(100) PRIMARY KEY,
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS suppliers (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                name VARCHAR(150) NOT NULL,
                phone VARCHAR(50) DEFAULT NULL,
                address VARCHAR(255) DEFAULT NULL,
                notes VARCHAR(255) DEFAULT NULL,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                INDEX idx_suppliers_owner_active (owner_id, is_active, name)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS purchases (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                supplier_id INT DEFAULT NULL,
                created_by INT DEFAULT NULL,
                total DECIMAL(15, 2) NOT NULL DEFAULT 0,
                note VARCHAR(255) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_purchases_owner_created (owner_id, created_at),
                CONSTRAINT fk_purchases_supplier FOREIGN KEY (supplier_id)
                    REFERENCES suppliers(id) ON DELETE SET NULL,
                CONSTRAINT fk_purchases_user FOREIGN KEY (created_by)
                    REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS purchase_items (
                id INT AUTO_INCREMENT PRIMARY KEY,
                purchase_id INT NOT NULL,
                barang_id INT DEFAULT NULL,
                nama_barang VARCHAR(200) NOT NULL,
                kode_barang VARCHAR(50) DEFAULT NULL,
                quantity INT NOT NULL,
                unit_cost DECIMAL(12, 2) NOT NULL,
                subtotal DECIMAL(15, 2) NOT NULL,
                CONSTRAINT fk_purchase_items_purchase FOREIGN KEY (purchase_id)
                    REFERENCES purchases(id) ON DELETE CASCADE,
                CONSTRAINT fk_purchase_items_barang FOREIGN KEY (barang_id)
                    REFERENCES barang(id) ON DELETE SET NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS supplier_returns (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                supplier_id INT DEFAULT NULL,
                created_by INT DEFAULT NULL,
                barang_id INT DEFAULT NULL,
                nama_barang VARCHAR(200) NOT NULL,
                kode_barang VARCHAR(50) DEFAULT NULL,
                quantity INT NOT NULL,
                unit_cost DECIMAL(12, 2) NOT NULL DEFAULT 0,
                total DECIMAL(15, 2) NOT NULL DEFAULT 0,
                note VARCHAR(255) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_supplier_returns_owner_created (owner_id, created_at),
                CONSTRAINT fk_supplier_returns_supplier FOREIGN KEY (supplier_id)
                    REFERENCES suppliers(id) ON DELETE SET NULL,
                CONSTRAINT fk_supplier_returns_user FOREIGN KEY (created_by)
                    REFERENCES users(id) ON DELETE SET NULL,
                CONSTRAINT fk_supplier_returns_barang FOREIGN KEY (barang_id)
                    REFERENCES barang(id) ON DELETE SET NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS kas_shifts (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                cashier_id INT DEFAULT NULL,
                cashier_name VARCHAR(100) NOT NULL,
                opening_cash DECIMAL(15, 2) NOT NULL DEFAULT 0,
                cash_sales DECIMAL(15, 2) DEFAULT NULL,
                noncash_sales DECIMAL(15, 2) DEFAULT NULL,
                expected_cash DECIMAL(15, 2) DEFAULT NULL,
                counted_cash DECIMAL(15, 2) DEFAULT NULL,
                cash_difference DECIMAL(15, 2) DEFAULT NULL,
                status ENUM('open', 'closed') NOT NULL DEFAULT 'open',
                opened_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                closed_at DATETIME DEFAULT NULL,
                INDEX idx_kas_shifts_owner_opened (owner_id, opened_at),
                INDEX idx_kas_shifts_cashier_status (cashier_id, status),
                CONSTRAINT fk_kas_shifts_cashier FOREIGN KEY (cashier_id)
                    REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        for column_name in ('cash_sales', 'noncash_sales'):
            cursor.execute(f"SHOW COLUMNS FROM kas_shifts LIKE '{column_name}'")
            if cursor.fetchone() is None:
                cursor.execute(
                    f"ALTER TABLE kas_shifts ADD COLUMN {column_name} DECIMAL(15, 2) DEFAULT NULL"
                )
        shift_columns = {
            'expected_laci': 'DECIMAL(15, 2) DEFAULT NULL',
            'counted_laci': 'DECIMAL(15, 2) DEFAULT NULL',
            'expected_operasional': 'DECIMAL(15, 2) DEFAULT NULL',
            'counted_operasional': 'DECIMAL(15, 2) DEFAULT NULL',
            'expected_rekening': 'DECIMAL(15, 2) DEFAULT NULL',
            'counted_rekening': 'DECIMAL(15, 2) DEFAULT NULL',
        }
        for column_name, column_type in shift_columns.items():
            cursor.execute(f"SHOW COLUMNS FROM kas_shifts LIKE '{column_name}'")
            if cursor.fetchone() is None:
                cursor.execute(
                    f"ALTER TABLE kas_shifts ADD COLUMN {column_name} {column_type}"
                )
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS kas_shift_movements (
                id INT AUTO_INCREMENT PRIMARY KEY,
                shift_id INT NOT NULL,
                direction ENUM('in', 'out') NOT NULL,
                account ENUM('laci', 'operasional', 'rekening') NOT NULL DEFAULT 'laci',
                category ENUM('kas_in', 'kas_out', 'modal', 'supplier_payment', 'transfer') NOT NULL DEFAULT 'kas_in',
                amount DECIMAL(15, 2) NOT NULL,
                note VARCHAR(255) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_kas_movements_shift_created (shift_id, created_at),
                CONSTRAINT fk_kas_movements_shift FOREIGN KEY (shift_id)
                    REFERENCES kas_shifts(id) ON DELETE CASCADE
            )
        """)
        movement_columns = {
            'account': "ENUM('laci', 'operasional', 'rekening') NOT NULL DEFAULT 'laci'",
            'category': "ENUM('kas_in', 'kas_out', 'modal', 'supplier_payment', 'transfer') NOT NULL DEFAULT 'kas_in'",
        }
        for column_name, column_type in movement_columns.items():
            cursor.execute(f"SHOW COLUMNS FROM kas_shift_movements LIKE '{column_name}'")
            if cursor.fetchone() is None:
                cursor.execute(
                    f"ALTER TABLE kas_shift_movements ADD COLUMN {column_name} {column_type}"
                )
        
        # Create barcode_produk table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS barcode_produk (
                id INT AUTO_INCREMENT PRIMARY KEY,
                nama_barang VARCHAR(200) NOT NULL,
                kategori_id INT NOT NULL,
                harga_beli DECIMAL(12, 2) NOT NULL,
                harga_jual DECIMAL(12, 2) NOT NULL,
                stok INT DEFAULT 0,
                ean13 VARCHAR(13) UNIQUE NOT NULL,
                jumlah_label INT DEFAULT 1,
                deskripsi TEXT,
                user_id INT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                FOREIGN KEY (kategori_id) REFERENCES kategori(id),
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)
        cursor.execute("SHOW COLUMNS FROM barcode_produk LIKE 'stok'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE barcode_produk ADD COLUMN stok INT DEFAULT 0")
        cursor.execute("SHOW COLUMNS FROM barcode_produk LIKE 'barang_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE barcode_produk ADD COLUMN barang_id INT DEFAULT NULL")
        cursor.execute("SHOW INDEX FROM barcode_produk WHERE Key_name = 'idx_barcode_produk_barang'")
        if not cursor.fetchall():
            cursor.execute("ALTER TABLE barcode_produk ADD INDEX idx_barcode_produk_barang (barang_id)")
        try:
            cursor.execute("""
                ALTER TABLE barcode_produk
                ADD CONSTRAINT fk_barcode_produk_barang
                FOREIGN KEY (barang_id) REFERENCES barang(id) ON DELETE CASCADE
            """)
        except Error:
            pass
        cursor.execute("""
            UPDATE barcode_produk bp
            JOIN barang b
              ON (b.barcode = bp.ean13 OR b.kode_barang = bp.ean13)
             AND b.user_id <=> bp.user_id
            SET bp.barang_id = b.id
            WHERE bp.barang_id IS NULL
        """)
        cursor.execute("""
            UPDATE barcode_produk bp
            JOIN barang b ON b.id = bp.barang_id
            SET bp.stok = b.stok
        """)
        cursor.execute("""
            SELECT migration_key
            FROM stock_mutation_migrations
            WHERE migration_key = 'initial_stock_snapshot_v1'
        """)
        if cursor.fetchone() is None:
            cursor.execute("""
                SELECT b.user_id, b.id, b.nama_barang, b.kode_barang, b.stok
                FROM barang b
                WHERE b.user_id IS NOT NULL AND b.stok > 0
                  AND NOT EXISTS (
                      SELECT 1 FROM stock_mutations sm
                      WHERE sm.owner_id = b.user_id AND sm.barang_id = b.id
                        AND sm.mutation_type = 'opening_balance'
                        AND sm.reference_code = 'BASELINE'
                  )
            """)
            for owner_id, barang_id, nama_barang, kode_barang, stock in cursor.fetchall():
                cursor.execute("""
                    INSERT INTO stock_mutations (
                        owner_id, barang_id, nama_barang, kode_barang,
                        mutation_type, quantity_in, quantity_out, stock_before,
                        stock_after, reason, reference_code, user_name, user_role
                    )
                    VALUES (%s, %s, %s, %s, 'opening_balance', %s, 0, 0, %s,
                            %s, 'BASELINE', 'Sistem', 'system')
                """, (
                    owner_id, barang_id, nama_barang, kode_barang, stock, stock,
                    'Saldo awal saat riwayat mutasi stok diaktifkan.'
                ))
            cursor.execute("""
                INSERT INTO stock_mutation_migrations (migration_key)
                VALUES ('initial_stock_snapshot_v1')
            """)
        
        # Create transaksi table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS transaksi (
                id INT AUTO_INCREMENT PRIMARY KEY,
                kode_transaksi VARCHAR(50) UNIQUE NOT NULL,
                user_id INT DEFAULT NULL,
                owner_id INT DEFAULT NULL,
                nama_kasir VARCHAR(100) DEFAULT NULL,
                total DECIMAL(12, 2) NOT NULL,
                metode_pembayaran ENUM('tunai', 'qris', 'transfer') NOT NULL,
                jumlah_bayar DECIMAL(12, 2) NOT NULL,
                kembalian DECIMAL(12, 2) NOT NULL,
                status ENUM('selesai', 'batal') DEFAULT 'selesai',
                shift_id INT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        for column_name, column_definition in (
            ('owner_id', 'INT DEFAULT NULL'),
            ('nama_kasir', 'VARCHAR(100) DEFAULT NULL'),
        ):
            cursor.execute(f"SHOW COLUMNS FROM transaksi LIKE '{column_name}'")
            if cursor.fetchone() is None:
                cursor.execute(
                    f'ALTER TABLE transaksi ADD COLUMN {column_name} {column_definition}'
                )
        cursor.execute("""
            UPDATE transaksi t
            LEFT JOIN users u ON u.id = t.user_id
            SET t.nama_kasir = COALESCE(t.nama_kasir, u.nama_lengkap, 'Akun dihapus'),
                t.owner_id = COALESCE(t.owner_id, u.owner_id, u.id)
            WHERE t.nama_kasir IS NULL OR t.owner_id IS NULL
        """)
        cursor.execute("""
            SELECT kcu.CONSTRAINT_NAME, rc.DELETE_RULE
            FROM information_schema.KEY_COLUMN_USAGE kcu
            JOIN information_schema.REFERENTIAL_CONSTRAINTS rc
              ON rc.CONSTRAINT_SCHEMA = kcu.CONSTRAINT_SCHEMA
             AND rc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
            WHERE kcu.TABLE_SCHEMA = DATABASE()
              AND kcu.TABLE_NAME = 'transaksi'
              AND kcu.COLUMN_NAME = 'user_id'
              AND kcu.REFERENCED_TABLE_NAME = 'users'
        """)
        transaction_user_fks = cursor.fetchall()
        cursor.execute("SHOW COLUMNS FROM transaksi LIKE 'user_id'")
        user_id_column = cursor.fetchone()
        user_id_nullable = (
            user_id_column['Null'] == 'YES'
            if isinstance(user_id_column, dict)
            else user_id_column[2] == 'YES'
        )
        has_set_null_fk = (
            len(transaction_user_fks) == 1
            and transaction_user_fks[0][1].upper() == 'SET NULL'
        )
        if not user_id_nullable or not has_set_null_fk:
            for constraint in transaction_user_fks:
                constraint_name = constraint[0].replace('`', '``')
                cursor.execute(
                    f'ALTER TABLE transaksi DROP FOREIGN KEY `{constraint_name}`'
                )
            if not user_id_nullable:
                cursor.execute(
                    'ALTER TABLE transaksi MODIFY user_id INT DEFAULT NULL'
                )
            cursor.execute("""
                ALTER TABLE transaksi
                ADD CONSTRAINT fk_transaksi_user_id
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
            """)
        cursor.execute("SHOW INDEX FROM transaksi WHERE Key_name = 'idx_transaksi_owner_id'")
        if not cursor.fetchall():
            cursor.execute(
                'ALTER TABLE transaksi ADD INDEX idx_transaksi_owner_id (owner_id)'
            )
        cursor.execute("SHOW COLUMNS FROM transaksi LIKE 'nama_pelanggan'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE transaksi ADD COLUMN nama_pelanggan VARCHAR(200) DEFAULT NULL")
        cursor.execute("SHOW COLUMNS FROM transaksi LIKE 'member_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE transaksi ADD COLUMN member_id INT DEFAULT NULL")
        cursor.execute("SHOW COLUMNS FROM transaksi LIKE 'diskon_persen'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE transaksi ADD COLUMN diskon_persen DECIMAL(5, 2) NOT NULL DEFAULT 0")
        cursor.execute("SHOW COLUMNS FROM transaksi LIKE 'diskon_nominal'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE transaksi ADD COLUMN diskon_nominal DECIMAL(12, 2) NOT NULL DEFAULT 0")
        cursor.execute("SHOW COLUMNS FROM transaksi LIKE 'shift_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE transaksi ADD COLUMN shift_id INT DEFAULT NULL")
        cursor.execute("SHOW INDEX FROM transaksi WHERE Key_name = 'idx_transaksi_shift_id'")
        if not cursor.fetchall():
            cursor.execute("ALTER TABLE transaksi ADD INDEX idx_transaksi_shift_id (shift_id)")
        cursor.execute("SHOW COLUMNS FROM transaksi LIKE 'umkm_owner_id'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE transaksi ADD COLUMN umkm_owner_id INT DEFAULT NULL")
        cursor.execute("SHOW INDEX FROM transaksi WHERE Key_name = 'idx_transaksi_umkm_owner_id'")
        if not cursor.fetchall():
            cursor.execute(
                "ALTER TABLE transaksi ADD INDEX idx_transaksi_umkm_owner_id (umkm_owner_id)"
            )
        # Old POS sales predate the bookkeeping link. Point them at the linked
        # UMKM ledger when one exists so daily journals include past sales.
        cursor.execute("""
            UPDATE transaksi t
            LEFT JOIN users book
              ON book.role = 'umkm' AND book.pos_owner_id = t.owner_id
            SET t.umkm_owner_id = COALESCE(book.id, t.owner_id)
            WHERE t.umkm_owner_id IS NULL
        """)
        
        # Create detail_transaksi table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS detail_transaksi (
                id INT AUTO_INCREMENT PRIMARY KEY,
                transaksi_id INT NOT NULL,
                barang_id INT NOT NULL,
                harga_saat_transaksi DECIMAL(12, 2) NOT NULL,
                harga_modal_saat_transaksi DECIMAL(12, 2) DEFAULT NULL,
                jumlah INT NOT NULL,
                diskon_tipe VARCHAR(10) NOT NULL DEFAULT 'none',
                diskon_nilai DECIMAL(12, 2) NOT NULL DEFAULT 0,
                diskon_nominal DECIMAL(12, 2) NOT NULL DEFAULT 0,
                diskon_sumber VARCHAR(10) NOT NULL DEFAULT 'none',
                subtotal DECIMAL(12, 2) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (transaksi_id) REFERENCES transaksi(id),
                FOREIGN KEY (barang_id) REFERENCES barang(id)
            )
        """)
        ensure_id_primary_key(cursor, 'detail_transaksi')
        cursor.execute("SHOW COLUMNS FROM detail_transaksi LIKE 'harga_modal_saat_transaksi'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE detail_transaksi ADD COLUMN harga_modal_saat_transaksi DECIMAL(12, 2) DEFAULT NULL")
        cursor.execute("SHOW COLUMNS FROM detail_transaksi LIKE 'diskon_tipe'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE detail_transaksi ADD COLUMN diskon_tipe VARCHAR(10) NOT NULL DEFAULT 'none'")
        cursor.execute("SHOW COLUMNS FROM detail_transaksi LIKE 'diskon_nilai'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE detail_transaksi ADD COLUMN diskon_nilai DECIMAL(12, 2) NOT NULL DEFAULT 0")
        cursor.execute("SHOW COLUMNS FROM detail_transaksi LIKE 'diskon_nominal'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE detail_transaksi ADD COLUMN diskon_nominal DECIMAL(12, 2) NOT NULL DEFAULT 0")
        cursor.execute("SHOW COLUMNS FROM detail_transaksi LIKE 'diskon_sumber'")
        if cursor.fetchone() is None:
            cursor.execute("ALTER TABLE detail_transaksi ADD COLUMN diskon_sumber VARCHAR(10) NOT NULL DEFAULT 'none'")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sales_returns (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                transaction_id INT NOT NULL,
                transaction_item_id INT NOT NULL,
                barang_id INT DEFAULT NULL,
                created_by INT DEFAULT NULL,
                quantity INT NOT NULL,
                unit_price DECIMAL(12, 2) NOT NULL,
                total_refund DECIMAL(15, 2) NOT NULL,
                unit_cost DECIMAL(12, 2) NOT NULL DEFAULT 0,
                cost_total DECIMAL(15, 2) NOT NULL DEFAULT 0,
                restocked TINYINT(1) NOT NULL DEFAULT 0,
                reason VARCHAR(255) NOT NULL,
                request_key VARCHAR(64) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_sales_returns_request_key (request_key),
                INDEX idx_sales_returns_owner_created (owner_id, created_at, id),
                INDEX idx_sales_returns_transaction_item (transaction_item_id, id),
                CONSTRAINT fk_sales_returns_transaction FOREIGN KEY (transaction_id)
                    REFERENCES transaksi(id),
                CONSTRAINT fk_sales_returns_item FOREIGN KEY (transaction_item_id)
                    REFERENCES detail_transaksi(id),
                CONSTRAINT fk_sales_returns_barang FOREIGN KEY (barang_id)
                    REFERENCES barang(id) ON DELETE SET NULL,
                CONSTRAINT fk_sales_returns_user FOREIGN KEY (created_by)
                    REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        cursor.execute("SHOW COLUMNS FROM sales_returns LIKE 'request_key'")
        request_key_column = cursor.fetchone()
        if request_key_column is None:
            cursor.execute(
                "ALTER TABLE sales_returns ADD COLUMN request_key VARCHAR(64) NULL"
            )
            request_key_is_nullable = True
        else:
            request_key_is_nullable = (
                request_key_column.get('Null') == 'YES'
                if isinstance(request_key_column, dict)
                else request_key_column[2] == 'YES'
            )
        if request_key_is_nullable:
            cursor.execute("""
                UPDATE sales_returns
                SET request_key = CONCAT('legacy-', id)
                WHERE request_key IS NULL
            """)
            cursor.execute("""
                ALTER TABLE sales_returns
                MODIFY COLUMN request_key VARCHAR(64) NOT NULL
            """)
        cursor.execute("""
            SHOW INDEX FROM sales_returns
            WHERE Key_name = 'uq_sales_returns_request_key'
        """)
        if not cursor.fetchall():
            cursor.execute("""
                CREATE UNIQUE INDEX uq_sales_returns_request_key
                ON sales_returns (request_key)
            """)

        # Daily POS journals are closed in batches. A second batch is allowed
        # when a late sale arrives for a date that was already closed.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS umkm_pos_closings (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                closing_date DATE NOT NULL,
                batch_no INT NOT NULL DEFAULT 1,
                journal_id INT DEFAULT NULL,
                transaction_count INT NOT NULL DEFAULT 0,
                gross_total DECIMAL(15, 2) NOT NULL DEFAULT 0,
                discount_total DECIMAL(15, 2) NOT NULL DEFAULT 0,
                net_total DECIMAL(15, 2) NOT NULL DEFAULT 0,
                cost_total DECIMAL(15, 2) NOT NULL DEFAULT 0,
                closed_by INT DEFAULT NULL,
                closed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_umkm_pos_closing_batch (owner_id, closing_date, batch_no),
                INDEX idx_umkm_pos_closing_date (owner_id, closing_date),
                CONSTRAINT fk_umkm_pos_closing_journal FOREIGN KEY (journal_id)
                    REFERENCES umkm_journals(id) ON DELETE SET NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS umkm_pos_journal_links (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                journal_id INT NOT NULL,
                closing_id INT DEFAULT NULL,
                transaction_id INT NOT NULL,
                gross_amount DECIMAL(15, 2) NOT NULL DEFAULT 0,
                discount_amount DECIMAL(15, 2) NOT NULL DEFAULT 0,
                net_amount DECIMAL(15, 2) NOT NULL DEFAULT 0,
                cost_amount DECIMAL(15, 2) NOT NULL DEFAULT 0,
                payment_method VARCHAR(30) NOT NULL DEFAULT 'tunai',
                transaction_code VARCHAR(50) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE KEY uq_umkm_pos_link_transaction (owner_id, transaction_id),
                INDEX idx_umkm_pos_link_journal (owner_id, journal_id),
                CONSTRAINT fk_umkm_pos_link_journal FOREIGN KEY (journal_id)
                    REFERENCES umkm_journals(id) ON DELETE CASCADE,
                CONSTRAINT fk_umkm_pos_link_closing FOREIGN KEY (closing_id)
                    REFERENCES umkm_pos_closings(id) ON DELETE SET NULL,
                CONSTRAINT fk_umkm_pos_link_transaction FOREIGN KEY (transaction_id)
                    REFERENCES transaksi(id) ON DELETE CASCADE
            )
        """)
        
        # Do not recreate built-in accounts once web administration is set up.
        from app.security import hash_password
        cursor.execute("SELECT COUNT(*) FROM users WHERE role = 'web_admin'")
        web_admin_exists = cursor.fetchone()[0] > 0
        if not web_admin_exists:
            cursor.execute("SELECT COUNT(*) FROM users WHERE username = 'admin'")
            if cursor.fetchone()[0] == 0:
                cursor.execute("""
                    INSERT INTO users
                        (username, password, nama_lengkap, role, must_change_credentials)
                    VALUES ('admin', %s, 'Administrator', 'admin', 1)
                """, (hash_password('admin123'),))
            cursor.execute("""
                INSERT INTO users
                    (username, password, nama_lengkap, role, must_change_credentials)
                SELECT 'umkm', %s, 'Pembukuan UMKM', 'umkm', 1
                WHERE NOT EXISTS (SELECT 1 FROM users WHERE username = 'umkm')
            """, (hash_password('umkm123'),))
        cursor.execute("UPDATE users SET owner_id = id WHERE role = 'admin' AND owner_id IS NULL")
        cursor.execute("UPDATE users SET owner_id = id WHERE username = 'umkm' AND role = 'umkm' AND owner_id IS NULL")
        cursor.execute("SELECT id FROM users WHERE username = 'umkm' AND role = 'umkm' LIMIT 1")
        umkm_user = cursor.fetchone()
        if not umkm_user:
            cursor.execute("SELECT role FROM users WHERE username = 'umkm' LIMIT 1")
            conflicting_user = cursor.fetchone()
            if conflicting_user:
                cursor.close()
                connection.close()
                raise RuntimeError(
                    "The username 'umkm' is already assigned to a non-UMKM account. "
                    "Rename that account before creating the dedicated UMKM login."
                )
        # Every UMKM ledger gets the full chart of accounts, including the
        # accounts used by automatic POS purchase/sale journals.
        from app.accounting import seed_chart_accounts
        cursor.execute("SELECT id FROM users WHERE role = 'umkm'")
        for umkm_account in cursor.fetchall():
            seed_chart_accounts(umkm_account[0], cursor)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                id INT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT DEFAULT NULL,
                nama_toko VARCHAR(200) DEFAULT 'SICATAT.IN',
                alamat TEXT,
                telepon VARCHAR(50),
                email VARCHAR(100),
                notification_email VARCHAR(150) DEFAULT NULL,
                logo VARCHAR(255),
                footer_message VARCHAR(255) DEFAULT 'Terima kasih atas kunjungan Anda',
                low_stock_threshold INT DEFAULT 10,
                email_notification TINYINT(1) DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uq_settings_owner_id (owner_id)
            )
        """)
        ensure_id_primary_key(cursor, 'settings')
        settings_columns = {
            'owner_id': "INT DEFAULT NULL",
            'notification_email': "VARCHAR(150) DEFAULT NULL",
            'footer_message': "VARCHAR(255) DEFAULT 'Terima kasih atas kunjungan Anda'",
            'low_stock_threshold': "INT DEFAULT 10",
            'email_notification': "TINYINT(1) DEFAULT 0",
        }
        for column_name, column_definition in settings_columns.items():
            cursor.execute(f"SHOW COLUMNS FROM settings LIKE '{column_name}'")
            if cursor.fetchone() is None:
                cursor.execute(f"ALTER TABLE settings ADD COLUMN {column_name} {column_definition}")

        cursor.execute("SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1")
        first_admin = cursor.fetchone()
        if first_admin:
            cursor.execute(
                "SELECT id FROM settings WHERE owner_id IS NULL ORDER BY id LIMIT 1"
            )
            legacy_settings = cursor.fetchone()
            if legacy_settings:
                cursor.execute(
                    "UPDATE settings SET owner_id = %s WHERE id = %s",
                    (first_admin[0], legacy_settings[0])
                )

        cursor.execute("SHOW INDEX FROM settings WHERE Key_name = 'uq_settings_owner_id'")
        if not cursor.fetchall():
            cursor.execute("ALTER TABLE settings ADD UNIQUE KEY uq_settings_owner_id (owner_id)")
        
        # Check if kategori exists, if not create default kategori
        cursor.execute("SELECT COUNT(*) FROM kategori")
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                INSERT INTO kategori (nama_kategori, deskripsi)
                VALUES 
                ('Makanan', 'Semua produk makanan'),
                ('Minuman', 'Semua produk minuman'),
                ('Barang Umum', 'Barang umum lainnya')
            """)

        from app.utils import delete_user_transaction_history
        cursor.execute("""
            SELECT id, owner_id, role
            FROM users
            WHERE deleted_at IS NOT NULL AND role IN ('admin', 'kasir', 'umkm')
        """)
        previously_deleted_accounts = cursor.fetchall()
        for account_id, owner_id, role in previously_deleted_accounts:
            transaction_owner_id = (
                owner_id or account_id if role in ('admin', 'umkm') else None
            )
            if delete_user_transaction_history(
                cursor, account_id, transaction_owner_id
            ):
                cursor.execute(
                    'UPDATE barcode_produk SET user_id = NULL WHERE user_id = %s',
                    (account_id,)
                )
                cursor.execute(
                    "DELETE FROM users WHERE id = %s AND deleted_at IS NOT NULL",
                    (account_id,)
                )
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS activity_logs (
                id BIGINT AUTO_INCREMENT PRIMARY KEY,
                owner_id INT NOT NULL,
                user_id INT DEFAULT NULL,
                user_name VARCHAR(150) DEFAULT NULL,
                user_role VARCHAR(30) DEFAULT NULL,
                action VARCHAR(120) NOT NULL,
                details VARCHAR(255) DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_activity_owner_created (owner_id, created_at),
                INDEX idx_activity_user_created (user_id, created_at)
            )
        """)
        connection.commit()
        cursor.close()
        connection.close()
        print("Database initialized successfully!")
        
    except Error as e:
        print(f"Error initializing database: {e}")
        raise
