from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional, Tuple, Union

from flask import current_app
from mysql.connector import Error

from app import get_db_connection
from app.accounting import (
    post_cash_movement_journal, post_purchase_journal,
    post_sales_return_journal, post_supplier_return_journal,
)
from app.utils import parse_indonesian_number, record_stock_mutation

STOCK_MUTATION_LABELS = {
    'opening_balance': 'Saldo awal',
    'purchase': 'Pembelian / stok masuk',
    'supplier_return': 'Retur supplier',
    'sales_return': 'Retur penjualan',
    'sale': 'Penjualan',
    'sale_cancellation': 'Pembatalan penjualan',
    'adjustment_in': 'Penyesuaian masuk',
    'adjustment_out': 'Penyesuaian keluar',
}


def _money(value, label):
    try:
        amount = Decimal(str(parse_indonesian_number(str(value)))).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f'{label} harus berupa angka yang valid.') from error
    if not amount.is_finite() or amount < 0:
        raise ValueError(f'{label} tidak boleh negatif.')
    return amount


def get_open_cash_shift(user_id, owner_id):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT *
            FROM kas_shifts
            WHERE cashier_id = %s AND owner_id = %s AND status = 'open'
            ORDER BY id DESC
            LIMIT 1
        """, (user_id, owner_id))
        return cursor.fetchone()
    except Error as error:
        current_app.logger.exception('Shift kasir gagal dimuat.')
        raise RuntimeError('Data shift tidak dapat dimuat.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def adjust_stock(
    owner_id: int,
    user_id: int,
    user_name: str,
    user_role: str,
    product_id: Union[str, int],
    direction: str,
    quantity: Union[str, int],
    reason: str,
):
    try:
        product_id = int(product_id)
        quantity = int(quantity)
    except (TypeError, ValueError) as error:
        raise ValueError('Barang atau jumlah mutasi tidak valid.') from error
    if product_id <= 0 or quantity <= 0 or direction not in {'in', 'out'}:
        raise ValueError('Jenis mutasi, barang, atau jumlah tidak valid.')
    reason = (reason or '').strip()
    if not reason or len(reason) > 255:
        raise ValueError('Catatan wajib diisi maksimal 255 karakter.')

    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, nama_barang, kode_barang, stok
            FROM barang
            WHERE id = %s AND user_id = %s AND is_active = 1
            FOR UPDATE
        """, (product_id, owner_id))
        product = cursor.fetchone()
        if not product:
            raise ValueError('Barang tidak ditemukan di katalog toko ini.')

        stock_before = int(product.get('stok') or 0)
        stock_after = (
            stock_before + quantity if direction == 'in'
            else stock_before - quantity
        )
        if stock_after < 0:
            raise ValueError('Stok keluar melebihi stok yang tersedia.')

        cursor.execute("""
            UPDATE barang SET stok = %s
            WHERE id = %s AND user_id = %s AND stok = %s
        """, (stock_after, product_id, owner_id, stock_before))
        if cursor.rowcount != 1:
            raise RuntimeError('Stok barang berubah. Muat ulang halaman dan coba kembali.')

        record_stock_mutation(
            cursor, owner_id, product_id, product['nama_barang'],
            product['kode_barang'],
            'adjustment_in' if direction == 'in' else 'adjustment_out',
            stock_before, stock_after, reason, user_id=user_id,
            user_name=user_name, user_role=user_role,
            reference_code='MUTASI MANUAL'
        )
        connection.commit()
        return {
            'nama_barang': product['nama_barang'],
            'stock_before': stock_before,
            'stock_after': stock_after,
        }
    except ValueError:
        connection.rollback()
        raise
    except RuntimeError:
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        current_app.logger.exception('Mutasi stok manual gagal disimpan.')
        raise RuntimeError('Mutasi stok tidak dapat disimpan.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def get_stock_mutations(owner_id: int, limit: int = 200):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, barang_id, nama_barang, kode_barang, mutation_type,
                   quantity_in, quantity_out, stock_before, stock_after,
                   reason, reference_code, user_name, user_role, created_at
            FROM stock_mutations
            WHERE owner_id = %s
            ORDER BY created_at DESC, id DESC
            LIMIT %s
        """, (owner_id, max(1, min(int(limit), 500))))
        return cursor.fetchall()
    except Error as error:
        current_app.logger.exception('Riwayat mutasi stok gagal dimuat.')
        raise RuntimeError('Riwayat mutasi stok tidak dapat dimuat.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def get_cash_shift_page_data(owner_id, user_id, role):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT *
            FROM kas_shifts
            WHERE cashier_id = %s AND owner_id = %s AND status = 'open'
            ORDER BY id DESC
            LIMIT 1
        """, (user_id, owner_id))
        active_shift = cursor.fetchone()
        summary = {
            'cash_sales': Decimal('0.00'),
            'noncash_sales': Decimal('0.00'),
            'qris_sales': Decimal('0.00'),
            'transfer_sales': Decimal('0.00'),
            'cash_in': Decimal('0.00'),
            'cash_out': Decimal('0.00'),
            'expected_cash': Decimal('0.00'),
            'expected_laci': Decimal('0.00'),
            'transaction_count': 0,
        }
        movements = []
        if active_shift:
            cursor.execute("""
                SELECT
                    COALESCE(SUM(CASE WHEN account = 'laci' AND direction = 'in' THEN amount ELSE 0 END), 0) AS cash_in,
                    COALESCE(SUM(CASE WHEN account = 'laci' AND direction = 'out' THEN amount ELSE 0 END), 0) AS cash_out
                FROM kas_shift_movements
                WHERE shift_id = %s
            """, (active_shift['id'],))
            movement_totals = cursor.fetchone()
            cursor.execute("""
                SELECT
                    COALESCE(SUM(CASE WHEN metode_pembayaran = 'tunai' THEN total ELSE 0 END), 0) AS cash_sales,
                    COALESCE(SUM(CASE WHEN metode_pembayaran != 'tunai' THEN total ELSE 0 END), 0) AS noncash_sales,
                    COALESCE(SUM(CASE WHEN metode_pembayaran = 'qris' THEN total ELSE 0 END), 0) AS qris_sales,
                    COALESCE(SUM(CASE WHEN metode_pembayaran = 'transfer' THEN total ELSE 0 END), 0) AS transfer_sales,
                    COUNT(*) AS transaction_count
                FROM transaksi
                WHERE shift_id = %s AND status = 'selesai'
            """, (active_shift['id'],))
            sales = cursor.fetchone()
            summary.update({
                'cash_sales': Decimal(str(sales['cash_sales'] or 0)),
                'noncash_sales': Decimal(str(sales['noncash_sales'] or 0)),
                'qris_sales': Decimal(str(sales['qris_sales'] or 0)),
                'transfer_sales': Decimal(str(sales['transfer_sales'] or 0)),
                'cash_in': Decimal(str(movement_totals['cash_in'] or 0)),
                'cash_out': Decimal(str(movement_totals['cash_out'] or 0)),
                'transaction_count': sales['transaction_count'] or 0,
            })
            opening = Decimal(str(active_shift['opening_cash'] or 0))
            summary['expected_laci'] = (
                opening + summary['cash_sales']
                + summary['cash_in'] - summary['cash_out']
            )
            summary['expected_cash'] = summary['expected_laci']
            cursor.execute("""
                SELECT direction, account, category, amount, note, created_at
                FROM kas_shift_movements
                WHERE shift_id = %s
                ORDER BY id DESC
            """, (active_shift['id'],))
            movements = cursor.fetchall()

        if role == 'admin':
            cursor.execute("""
                SELECT s.*,
                    COALESCE(s.cash_sales, (
                        SELECT SUM(t.total) FROM transaksi t
                        WHERE t.shift_id = s.id AND t.status = 'selesai'
                          AND t.metode_pembayaran = 'tunai'
                    ), 0) AS reported_cash_sales,
                    COALESCE(s.noncash_sales, (
                        SELECT SUM(t.total) FROM transaksi t
                        WHERE t.shift_id = s.id AND t.status = 'selesai'
                          AND t.metode_pembayaran != 'tunai'
                    ), 0) AS reported_noncash_sales
                FROM kas_shifts s
                WHERE s.owner_id = %s
                ORDER BY s.opened_at DESC
                LIMIT 30
            """, (owner_id,))
        else:
            cursor.execute("""
                SELECT s.*,
                    COALESCE(s.cash_sales, (
                        SELECT SUM(t.total) FROM transaksi t
                        WHERE t.shift_id = s.id AND t.status = 'selesai'
                          AND t.metode_pembayaran = 'tunai'
                    ), 0) AS reported_cash_sales,
                    COALESCE(s.noncash_sales, (
                        SELECT SUM(t.total) FROM transaksi t
                        WHERE t.shift_id = s.id AND t.status = 'selesai'
                          AND t.metode_pembayaran != 'tunai'
                    ), 0) AS reported_noncash_sales
                FROM kas_shifts s
                WHERE s.owner_id = %s AND s.cashier_id = %s
                ORDER BY s.opened_at DESC
                LIMIT 30
            """, (owner_id, user_id))
        history = cursor.fetchall()
        return active_shift, summary, movements, history
    except Error as error:
        current_app.logger.exception('Rekap shift kasir gagal dimuat.')
        raise RuntimeError('Rekap shift tidak dapat dimuat.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def open_cash_shift(user_id, owner_id, opening_cash):
    opening_cash = _money(opening_cash, 'Modal awal')
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute(
            """
            SELECT id, nama_lengkap, role, COALESCE(owner_id, id) AS store_owner_id
            FROM users WHERE id = %s FOR UPDATE
            """,
            (user_id,)
        )
        cashier = cursor.fetchone()
        if (
            not cashier
            or cashier['role'] not in {'admin', 'kasir'}
            or cashier['store_owner_id'] != owner_id
        ):
            raise ValueError('Akun kasir tidak ditemukan di toko ini.')
        cursor.execute("""
            SELECT id FROM kas_shifts
            WHERE cashier_id = %s AND status = 'open'
            LIMIT 1 FOR UPDATE
        """, (user_id,))
        if cursor.fetchone():
            raise ValueError('Akun ini masih memiliki shift yang terbuka.')
        cursor.execute("""
            INSERT INTO kas_shifts
                (owner_id, cashier_id, cashier_name, opening_cash, status)
            VALUES (%s, %s, %s, %s, 'open')
        """, (owner_id, user_id, cashier['nama_lengkap'], opening_cash))
        shift_id = cursor.lastrowid
        connection.commit()
        return shift_id
    except ValueError:
        connection.rollback()
        raise
    except RuntimeError:
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        current_app.logger.exception('Shift kasir gagal dibuka.')
        raise RuntimeError('Shift tidak dapat dibuka.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def add_cash_movement(user_id, owner_id, direction, amount, note, category=None):
    if direction not in {'in', 'out'}:
        raise ValueError('Jenis kas masuk atau keluar tidak valid.')
    default_category = 'kas_in' if direction == 'in' else 'kas_out'
    category = str(category or '').strip().lower() or default_category
    allowed_categories = (
        {'kas_in', 'modal', 'transfer'} if direction == 'in'
        else {'kas_out', 'supplier_payment', 'modal', 'transfer'}
    )
    if category not in allowed_categories:
        raise ValueError('Kategori kas masuk atau keluar tidak valid.')
    amount = _money(amount, 'Nominal')
    if amount <= 0:
        raise ValueError('Nominal harus lebih dari nol.')
    note = (note or '').strip()
    if len(note) > 255:
        raise ValueError('Catatan maksimal 255 karakter.')

    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id FROM kas_shifts
            WHERE cashier_id = %s AND owner_id = %s AND status = 'open'
            LIMIT 1 FOR UPDATE
        """, (user_id, owner_id))
        shift = cursor.fetchone()
        if not shift:
            raise ValueError('Buka shift terlebih dahulu.')
        cursor.execute("""
            INSERT INTO kas_shift_movements
                (shift_id, direction, account, category, amount, note)
            VALUES (%s, %s, 'laci', %s, %s, %s)
        """, (shift['id'], direction, category, amount, note or None))
        movement_id = cursor.lastrowid
        post_cash_movement_journal(
            cursor, owner_id, movement_id, direction, amount,
            category=category, note=note
        )
        connection.commit()
    except ValueError:
        connection.rollback()
        raise
    except RuntimeError:
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        current_app.logger.exception('Kas masuk/keluar gagal dicatat.')
        raise RuntimeError('Kas masuk/keluar tidak dapat dicatat.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def close_cash_shift(user_id, owner_id, counted_cash):
    counted_cash = _money(counted_cash, 'Kas fisik')
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, opening_cash
            FROM kas_shifts
            WHERE cashier_id = %s AND owner_id = %s AND status = 'open'
            LIMIT 1 FOR UPDATE
        """, (user_id, owner_id))
        shift = cursor.fetchone()
        if not shift:
            raise ValueError('Tidak ada shift terbuka untuk ditutup.')
        cursor.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN account = 'laci' AND direction = 'in' THEN amount ELSE 0 END), 0) AS laci_in,
                COALESCE(SUM(CASE WHEN account = 'laci' AND direction = 'out' THEN amount ELSE 0 END), 0) AS laci_out
            FROM kas_shift_movements
            WHERE shift_id = %s
        """, (shift['id'],))
        movements = cursor.fetchone()
        cursor.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN metode_pembayaran = 'tunai' THEN total ELSE 0 END), 0) AS cash_sales,
                COALESCE(SUM(CASE WHEN metode_pembayaran != 'tunai' THEN total ELSE 0 END), 0) AS noncash_sales
            FROM transaksi
            WHERE shift_id = %s AND status = 'selesai'
        """, (shift['id'],))
        sales = cursor.fetchone()
        laci_in = Decimal(str(movements['laci_in'] or 0))
        laci_out = Decimal(str(movements['laci_out'] or 0))
        expected_laci = (
            Decimal(str(shift['opening_cash'] or 0))
            + Decimal(str(sales['cash_sales'] or 0))
            + laci_in - laci_out
        )
        expected_cash = expected_laci

        difference = counted_cash - expected_cash
        cursor.execute("""
            UPDATE kas_shifts
            SET status = 'closed', closed_at = CURRENT_TIMESTAMP,
                cash_sales = %s, noncash_sales = %s,
                expected_cash = %s, counted_cash = %s, cash_difference = %s,
                expected_laci = %s, counted_laci = %s
            WHERE id = %s AND status = 'open'
        """, (
            Decimal(str(sales['cash_sales'] or 0)),
            Decimal(str(sales['noncash_sales'] or 0)),
            expected_laci, counted_cash, difference,
            expected_laci, counted_cash,
            shift['id']
        ))
        if cursor.rowcount != 1:
            raise RuntimeError('Shift sudah ditutup atau berubah. Muat ulang halaman.')
        connection.commit()
        return {
            'expected_cash': expected_cash,
            'counted_cash': counted_cash,
            'cash_difference': difference,
            'expected_laci': expected_laci,
            'counted_laci': counted_cash,
        }
    except ValueError:
        connection.rollback()
        raise
    except RuntimeError:
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        current_app.logger.exception('Shift kasir gagal ditutup.')
        raise RuntimeError('Shift tidak dapat ditutup.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def save_purchase(
    owner_id, user_id, supplier_id, items, note,
    actor_name=None, actor_role=None, payment_method=None
):
    if not items:
        raise ValueError('Tambahkan minimal satu barang ke pembelian.')
    note = (note or '').strip()
    if len(note) > 255:
        raise ValueError('Catatan maksimal 255 karakter.')
    payment_method = str(payment_method or 'tunai').strip().lower() or 'tunai'
    if payment_method not in {'tunai', 'transfer'}:
        raise ValueError('Metode pembayaran pembelian tidak valid.')

    normalized_items = []
    seen_product_ids = set()
    for item in items:
        try:
            product_id = int(item['barang_id'])
            quantity = int(item['jumlah'])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError('Barang atau jumlah pembelian tidak valid.') from error
        if product_id <= 0 or quantity <= 0:
            raise ValueError('Barang dan jumlah pembelian harus lebih dari nol.')
        if product_id in seen_product_ids:
            raise ValueError('Barang yang sama tidak boleh dimasukkan lebih dari satu kali.')
        seen_product_ids.add(product_id)
        unit_cost = _money(item.get('harga_beli'), 'Harga beli')
        normalized_items.append((product_id, quantity, unit_cost))

    if supplier_id in (None, ''):
        supplier_id = None
    else:
        try:
            supplier_id = int(supplier_id)
        except (TypeError, ValueError) as error:
            raise ValueError('Supplier tidak valid.') from error

    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        if supplier_id is not None:
            cursor.execute("""
                SELECT id FROM suppliers
                WHERE id = %s AND owner_id = %s AND is_active = 1
            """, (supplier_id, owner_id))
            if not cursor.fetchone():
                raise ValueError('Supplier tidak ditemukan atau sudah dinonaktifkan.')

        products = []
        total = Decimal('0.00')
        for product_id, quantity, unit_cost in normalized_items:
            cursor.execute("""
                SELECT id, nama_barang, kode_barang, stok
                FROM barang
                WHERE id = %s AND user_id = %s
                FOR UPDATE
            """, (product_id, owner_id))
            product = cursor.fetchone()
            if not product:
                raise ValueError('Salah satu barang tidak ditemukan di toko ini.')
            line_total = unit_cost * quantity
            total += line_total
            products.append((product, quantity, unit_cost, line_total))

        cursor.execute("""
            INSERT INTO purchases (owner_id, supplier_id, created_by, total, note)
            VALUES (%s, %s, %s, %s, %s)
        """, (owner_id, supplier_id, user_id, total, note or None))
        purchase_id = cursor.lastrowid
        for product, quantity, unit_cost, line_total in products:
            cursor.execute("""
                INSERT INTO purchase_items
                    (purchase_id, barang_id, nama_barang, kode_barang, quantity, unit_cost, subtotal)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (
                purchase_id, product['id'], product['nama_barang'],
                product['kode_barang'], quantity, unit_cost, line_total
            ))
            cursor.execute("""
                UPDATE barang
                SET stok = stok + %s, harga_beli = %s
                WHERE id = %s AND user_id = %s
            """, (quantity, unit_cost, product['id'], owner_id))
            if cursor.rowcount != 1:
                raise RuntimeError('Stok barang tidak berhasil diperbarui.')
            stock_before = int(product.get('stok') or 0)
            record_stock_mutation(
                cursor, owner_id, product['id'], product['nama_barang'],
                product['kode_barang'], 'purchase', stock_before,
                stock_before + quantity,
                note or f'Pembelian #{purchase_id}',
                user_id=user_id, user_name=actor_name, user_role=actor_role,
                reference_code=f'PEMBELIAN #{purchase_id}'
            )
        post_purchase_journal(
            cursor, owner_id, purchase_id, total,
            supplier_id=supplier_id, payment_method=payment_method, note=note
        )
        connection.commit()
        return purchase_id, total
    except ValueError:
        connection.rollback()
        raise
    except RuntimeError:
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        current_app.logger.exception('Pembelian dan stok masuk gagal disimpan.')
        raise RuntimeError('Pembelian tidak dapat disimpan.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def save_supplier_return(
    owner_id: int,
    user_id: int,
    supplier_id: Optional[Union[str, int]],
    product_id: Optional[Union[str, int]],
    quantity: Optional[Union[str, int]],
    note: Optional[str],
    actor_name: Optional[str] = None,
    actor_role: Optional[str] = None,
) -> Tuple[int, Decimal]:
    try:
        supplier_id = int(supplier_id)
        product_id = int(product_id)
        quantity = int(quantity)
    except (TypeError, ValueError) as error:
        raise ValueError('Supplier, barang, atau jumlah retur tidak valid.') from error
    if supplier_id <= 0 or product_id <= 0 or quantity <= 0:
        raise ValueError('Supplier, barang, dan jumlah retur harus valid.')
    note = (note or '').strip()
    if len(note) > 255:
        raise ValueError('Catatan retur maksimal 255 karakter.')

    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id FROM suppliers
            WHERE id = %s AND owner_id = %s AND is_active = 1
            FOR UPDATE
        """, (supplier_id, owner_id))
        if not cursor.fetchone():
            raise ValueError('Supplier tidak ditemukan atau sudah dinonaktifkan.')

        cursor.execute("""
            SELECT id, nama_barang, kode_barang, harga_beli, stok
            FROM barang
            WHERE id = %s AND user_id = %s
            FOR UPDATE
        """, (product_id, owner_id))
        product = cursor.fetchone()
        if not product:
            raise ValueError('Barang tidak ditemukan di toko ini.')
        if int(product['stok'] or 0) < quantity:
            raise ValueError('Jumlah retur melebihi stok barang yang tersedia.')

        unit_cost = _money(product['harga_beli'], 'Harga beli barang')
        total = unit_cost * quantity
        cursor.execute("""
            INSERT INTO supplier_returns
                (owner_id, supplier_id, created_by, barang_id, nama_barang,
                 kode_barang, quantity, unit_cost, total, note)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            owner_id, supplier_id, user_id, product['id'],
            product['nama_barang'], product['kode_barang'], quantity,
            unit_cost, total, note or None
        ))
        return_id = cursor.lastrowid
        if return_id is None:
            raise RuntimeError('Nomor retur tidak berhasil dibuat.')
        cursor.execute("""
            UPDATE barang
            SET stok = stok - %s
            WHERE id = %s AND user_id = %s AND stok >= %s
        """, (quantity, product['id'], owner_id, quantity))
        if cursor.rowcount != 1:
            raise RuntimeError('Stok barang berubah. Muat ulang halaman dan coba kembali.')
        stock_before = int(product['stok'] or 0)
        record_stock_mutation(
            cursor, owner_id, product['id'], product['nama_barang'],
            product['kode_barang'], 'supplier_return', stock_before,
            stock_before - quantity,
            note or f'Retur supplier #{return_id}',
            user_id=user_id, user_name=actor_name, user_role=actor_role,
            reference_code=f'RETUR SUPPLIER #{return_id}'
        )
        post_supplier_return_journal(
            cursor, owner_id, return_id, total,
            supplier_id=supplier_id, note=note
        )
        connection.commit()
        return return_id, total
    except ValueError:
        connection.rollback()
        raise
    except RuntimeError:
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        current_app.logger.exception('Retur barang ke supplier gagal disimpan.')
        raise RuntimeError('Retur barang tidak dapat disimpan.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def save_sales_return(
    owner_id: int,
    user_id: int,
    transaction_id: Optional[Union[str, int]],
    transaction_item_id: Optional[Union[str, int]],
    quantity: Optional[Union[str, int]],
    item_condition: str,
    reason: Optional[str],
    idempotency_key: str,
    actor_name: Optional[str] = None,
    actor_role: Optional[str] = None,
) -> Tuple[int, Decimal]:
    try:
        transaction_id = int(transaction_id)
        transaction_item_id = int(transaction_item_id)
        quantity = int(quantity)
    except (TypeError, ValueError) as error:
        raise ValueError('Transaksi, barang, atau jumlah retur tidak valid.') from error
    if transaction_id <= 0 or transaction_item_id <= 0 or quantity <= 0:
        raise ValueError('Transaksi, barang, dan jumlah retur harus valid.')
    if item_condition not in {'resellable', 'damaged'}:
        raise ValueError('Kondisi barang retur tidak valid.')
    reason = (reason or '').strip()
    if not reason or len(reason) > 255:
        raise ValueError('Alasan retur wajib diisi maksimal 255 karakter.')
    idempotency_key = str(idempotency_key or '').strip()
    if not 20 <= len(idempotency_key) <= 64:
        raise ValueError('Token pengiriman retur tidak valid. Muat ulang halaman.')

    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database tidak dapat dihubungi.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, total_refund FROM sales_returns
            WHERE request_key = %s
            LIMIT 1 FOR UPDATE
        """, (idempotency_key,))
        existing_return = cursor.fetchone()
        if existing_return:
            connection.commit()
            return int(existing_return['id']), Decimal(str(existing_return['total_refund']))

        cursor.execute("""
            SELECT id, kode_transaksi, status, metode_pembayaran
            FROM transaksi
            WHERE id = %s AND owner_id = %s
            LIMIT 1 FOR UPDATE
        """, (transaction_id, owner_id))
        transaction = cursor.fetchone()
        if not transaction or transaction['status'] != 'selesai':
            raise ValueError('Transaksi tidak ditemukan atau sudah dibatalkan.')

        cursor.execute("""
            SELECT dt.id, dt.barang_id, dt.jumlah, dt.subtotal,
                   COALESCE(dt.harga_modal_saat_transaksi, b.harga_beli, 0) AS unit_cost,
                   b.nama_barang, b.kode_barang, b.stok
            FROM detail_transaksi dt
            JOIN barang b ON b.id = dt.barang_id AND b.user_id = %s
            WHERE dt.id = %s AND dt.transaksi_id = %s
            LIMIT 1 FOR UPDATE
        """, (owner_id, transaction_item_id, transaction_id))
        item = cursor.fetchone()
        if not item:
            raise ValueError('Barang tidak ditemukan pada transaksi ini.')

        cursor.execute("""
            SELECT COALESCE(SUM(quantity), 0) AS returned_quantity,
                   COALESCE(SUM(total_refund), 0) AS refunded_total
            FROM sales_returns WHERE transaction_item_id = %s
        """, (transaction_item_id,))
        previous = cursor.fetchone() or {}
        sold_quantity = int(item['jumlah'] or 0)
        if sold_quantity <= 0:
            raise ValueError('Jumlah barang pada transaksi tidak valid.')
        already_returned = int(previous.get('returned_quantity') or 0)
        remaining_quantity = sold_quantity - already_returned
        if quantity > remaining_quantity:
            raise ValueError(
                f'Jumlah retur melebihi sisa barang yang dapat diretur ({remaining_quantity}).'
            )

        subtotal = _money(item['subtotal'], 'Nilai barang')
        refunded_before = _money(previous.get('refunded_total'), 'Nilai retur sebelumnya')
        remaining_value = subtotal - refunded_before
        if quantity == remaining_quantity:
            refund_total = remaining_value
        else:
            unit_price = (subtotal / sold_quantity).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )
            refund_total = unit_price * quantity
        if refund_total <= 0 or refund_total > remaining_value:
            raise ValueError('Nilai pengembalian dana tidak valid.')
        unit_cost = _money(item['unit_cost'], 'Harga modal barang')
        cost_total = unit_cost * quantity
        restocked = item_condition == 'resellable'

        cursor.execute("""
            INSERT INTO sales_returns
                (owner_id, transaction_id, transaction_item_id, barang_id,
                 created_by, quantity, unit_price, total_refund, unit_cost,
                 cost_total, restocked, reason, request_key)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            owner_id, transaction_id, transaction_item_id, item['barang_id'],
            user_id, quantity,
            (refund_total / quantity).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP),
            refund_total, unit_cost, cost_total, int(restocked), reason,
            idempotency_key
        ))
        return_id = cursor.lastrowid
        if not return_id:
            raise RuntimeError('Nomor retur tidak berhasil dibuat.')

        if restocked:
            stock_before = int(item['stok'] or 0)
            stock_after = stock_before + quantity
            cursor.execute("""
                UPDATE barang SET stok = %s
                WHERE id = %s AND user_id = %s
            """, (stock_after, item['barang_id'], owner_id))
            if cursor.rowcount != 1:
                raise RuntimeError('Stok barang berubah. Muat ulang halaman dan coba kembali.')
            record_stock_mutation(
                cursor, owner_id, item['barang_id'], item['nama_barang'],
                item['kode_barang'], 'sales_return', stock_before, stock_after,
                reason, user_id=user_id, user_name=actor_name,
                user_role=actor_role,
                reference_code=f'RETUR PENJUALAN #{return_id}'
            )

        _journal_id, journal_created = post_sales_return_journal(
            cursor, owner_id, return_id, transaction_id, refund_total,
            transaction['metode_pembayaran'], cost_total, restocked, reason
        )
        if not journal_created:
            raise RuntimeError('Jurnal retur tidak berhasil dibuat.')
        connection.commit()
        return int(return_id), refund_total
    except ValueError:
        connection.rollback()
        raise
    except RuntimeError:
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        current_app.logger.exception('Retur penjualan gagal disimpan.')
        raise RuntimeError('Retur penjualan tidak dapat disimpan.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()
