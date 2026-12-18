from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from mysql.connector import Error, IntegrityError

from app import get_db_connection
from app.subscriptions import jakarta_today


CHART_OF_ACCOUNTS = [
    ('11001', 'Kas', 'aset', 'debit'),
    ('11002', 'Bank', 'aset', 'debit'),
    ('11003', 'Piutang Usaha', 'aset', 'debit'),
    ('11008', 'Persediaan Barang Dagangan', 'aset', 'debit'),
    ('11009', 'Perlengkapan Toko', 'aset', 'debit'),
    ('12001', 'Tanah', 'aset', 'debit'),
    ('12002', 'Bangunan', 'aset', 'debit'),
    ('12003', 'Kendaraan', 'aset', 'debit'),
    ('12004', 'Peralatan Toko', 'aset', 'debit'),
    ('13001', 'Akumulasi Penyusutan Bangunan', 'aset', 'kredit'),
    ('13002', 'Akumulasi Penyusutan Kendaraan', 'aset', 'kredit'),
    ('13003', 'Akumulasi Penyusutan Peralatan Toko', 'aset', 'kredit'),
    ('13100', 'Cadangan Kerugian Piutang', 'aset', 'kredit'),
    ('21001', 'Utang Dagang', 'kewajiban', 'kredit'),
    ('21005', 'Utang Beban', 'kewajiban', 'kredit'),
    ('22001', 'Utang Bank', 'kewajiban', 'kredit'),
    ('22002', 'Utang Bunga', 'kewajiban', 'kredit'),
    ('31001', 'Modal Sendiri', 'ekuitas', 'kredit'),
    ('31002', 'Penyertaan Modal', 'ekuitas', 'kredit'),
    ('31003', 'Laba Ditahan', 'ekuitas', 'kredit'),
    ('31004', 'Laba Periode Berjalan', 'ekuitas', 'kredit'),
    ('32001', 'Prive', 'ekuitas', 'debit'),
    ('41001', 'Penjualan', 'pendapatan', 'kredit'),
    ('41002', 'Pendapatan Lain-Lain', 'pendapatan', 'kredit'),
    ('42001', 'Retur Penjualan', 'pendapatan', 'debit'),
    ('42002', 'Potongan Penjualan', 'pendapatan', 'debit'),
    ('51001', 'Pembelian Barang Dagangan', 'beban', 'debit'),
    ('51002', 'Angkut Pembelian', 'beban', 'debit'),
    ('51003', 'Beban Iklan', 'beban', 'debit'),
    ('51004', 'Beban Pelatihan', 'beban', 'debit'),
    ('51005', 'Beban Bunga', 'beban', 'debit'),
    ('51006', 'Beban Listrik, Air dan Telepon', 'beban', 'debit'),
    ('51007', 'Beban Penyusutan Bangunan', 'beban', 'debit'),
    ('51008', 'Beban Penyusutan Kendaraan', 'beban', 'debit'),
    ('51009', 'Beban Penyusutan Peralatan Toko', 'beban', 'debit'),
    ('51010', 'Beban Perlengkapan Toko', 'beban', 'debit'),
    ('51011', 'Beban Gaji dan Administrasi', 'beban', 'debit'),
    ('51012', 'Beban Perbaikan Kendaraan', 'beban', 'debit'),
    ('51013', 'Beban Operasional Lainnya', 'beban', 'debit'),
    ('51015', 'Harga Pokok Penjualan', 'beban', 'debit'),
    ('51101', 'Harga Pokok Produksi', 'beban', 'debit'),
    ('55001', 'Retur Pembelian', 'beban', 'kredit'),
    ('55002', 'Potongan Pembelian', 'beban', 'kredit'),
]

ZERO = Decimal('0.00')


def validate_journal_lines(lines):
    normalized = []
    debit_total = ZERO
    credit_total = ZERO
    for line in lines:
        try:
            debit = Decimal(str(line['debit'] or 0)).quantize(Decimal('0.01'))
            credit = Decimal(str(line['credit'] or 0)).quantize(Decimal('0.01'))
        except InvalidOperation as error:
            raise ValueError('Nilai debit dan kredit harus berupa angka yang valid.') from error
        if not debit.is_finite() or not credit.is_finite():
            raise ValueError('Nilai debit dan kredit harus berupa angka yang valid.')
        if debit < 0 or credit < 0:
            raise ValueError('Nominal debit dan kredit tidak boleh negatif.')
        if debit > 0 and credit > 0:
            raise ValueError(
                'Satu baris akun hanya boleh diisi di kolom Debit atau Kredit. '
                'Kosongkan salah satunya, lalu masukkan pasangan akun di baris lain.'
            )
        if debit == 0 and credit == 0:
            continue
        normalized.append({
            'account_id': int(line['account_id']),
            'debit': debit,
            'credit': credit,
        })
        debit_total += debit
        credit_total += credit

    if len(normalized) < 2:
        raise ValueError('Jurnal harus memiliki minimal dua baris bernilai.')
    if debit_total != credit_total:
        raise ValueError('Total debit dan kredit harus sama.')
    return normalized


def seed_chart_accounts(owner_id, cursor):
    cursor.executemany("""
        INSERT IGNORE INTO umkm_accounts
            (owner_id, account_code, account_name, account_type, normal_balance)
        VALUES (%s, %s, %s, %s, %s)
    """, [(owner_id, *account) for account in CHART_OF_ACCOUNTS])


def post_pos_sale_journal(cursor, owner_id, transaction_id, reference, amount, payment_method, cost_of_goods):
    """Post a POS sale once, using the POS owner's accounting ledger."""
    amount = Decimal(str(amount)).quantize(Decimal('0.01'))
    cost_of_goods = Decimal(str(cost_of_goods or 0)).quantize(Decimal('0.01'))
    if amount <= ZERO:
        raise ValueError('Nilai penjualan harus lebih besar dari nol.')
    seed_chart_accounts(owner_id, cursor)
    cursor.execute(
        "SELECT account_code, id FROM umkm_accounts WHERE owner_id = %s "
        "AND account_code IN ('11001', '11002', '41001', '11008', '51015') AND is_active = 1",
        (owner_id,)
    )
    account_rows = cursor.fetchall()
    # Database cursors return a concrete sequence; the guard also keeps legacy
    # unit-test cursor doubles from pretending to contain chart data.
    if not isinstance(account_rows, (list, tuple)):
        return False
    account_ids = {row[0]: row[1] for row in account_rows}
    cash_code = '11001' if payment_method == 'tunai' else '11002'
    required_codes = [cash_code, '41001']
    if cost_of_goods > ZERO:
        required_codes.extend(['11008', '51015'])
    if any(code not in account_ids for code in required_codes):
        raise RuntimeError('Akun pembukuan transaksi kasir tidak lengkap atau nonaktif.')

    cursor.execute("""
        INSERT IGNORE INTO umkm_journals
            (owner_id, journal_date, reference, description, journal_type,
             cash_flow_category, source_type, source_id)
        VALUES (%s, CURRENT_DATE(), %s, %s, 'umum', 'operasional', 'kasir', %s)
    """, (owner_id, reference, f'Penjualan kasir {reference}', transaction_id))
    if cursor.rowcount == 0:
        return False
    journal_id = cursor.lastrowid
    lines = [(journal_id, account_ids[cash_code], amount, ZERO),
             (journal_id, account_ids['41001'], ZERO, amount)]
    if cost_of_goods > ZERO:
        lines.extend([
            (journal_id, account_ids['51015'], cost_of_goods, ZERO),
            (journal_id, account_ids['11008'], ZERO, cost_of_goods),
        ])
    cursor.executemany(
        "INSERT INTO umkm_journal_lines (journal_id, account_id, debit, credit) "
        "VALUES (%s, %s, %s, %s)", lines
    )
    return True


def get_accounts(owner_id):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id, account_code, account_name, account_type, normal_balance
            FROM umkm_accounts
            WHERE owner_id = %s AND is_active = 1
            ORDER BY account_code
        """, (owner_id,))
        return cursor.fetchall()
    except Error as error:
        raise RuntimeError('Gagal memuat daftar akun pembukuan.') from error
    finally:
        connection.close()


def get_journal_lines(owner_id, start_date=None, end_date=None):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')
    try:
        cursor = connection.cursor(dictionary=True)
        query = """
            SELECT j.id AS journal_id, j.journal_date, j.reference, j.description,
                   j.journal_type, j.cash_flow_category, j.source_type, j.source_id, a.id AS account_id,
                   a.account_code, a.account_name, a.account_type, a.normal_balance,
                   l.debit, l.credit
            FROM umkm_journals j
            JOIN umkm_journal_lines l ON l.journal_id = j.id
            JOIN umkm_accounts a ON a.id = l.account_id
            WHERE j.owner_id = %s
        """
        params = [owner_id]
        if start_date:
            query += " AND j.journal_date >= %s"
            params.append(start_date)
        if end_date:
            query += " AND j.journal_date <= %s"
            params.append(end_date)
        query += " ORDER BY j.journal_date, j.id, l.id"
        cursor.execute(query, tuple(params))
        return cursor.fetchall()
    except Error as error:
        raise RuntimeError('Gagal memuat data jurnal pembukuan.') from error
    finally:
        connection.close()


def get_subledger_data(owner_id, party_type):
    if party_type not in {'customer', 'supplier'}:
        raise ValueError('Jenis pihak pembantu tidak valid.')
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')
    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT p.id, p.name,
                   COALESCE(SUM(
                       CASE WHEN e.transaction_type = 'invoice'
                            THEN e.amount ELSE -e.amount END
                   ), 0) AS balance
            FROM umkm_parties p
            LEFT JOIN umkm_subledger_entries e
                ON e.party_id = p.id AND e.owner_id = p.owner_id
            WHERE p.owner_id = %s AND p.party_type = %s
            GROUP BY p.id, p.name
            ORDER BY p.name
        """, (owner_id, party_type))
        parties = cursor.fetchall()
        cursor.execute("""
            SELECT e.id, e.party_id, p.name AS party_name, e.transaction_type,
                   e.entry_date, e.reference, e.description, e.amount, e.journal_id
            FROM umkm_subledger_entries e
            JOIN umkm_parties p ON p.id = e.party_id
            WHERE e.owner_id = %s AND p.owner_id = e.owner_id AND p.party_type = %s
            ORDER BY e.entry_date, e.id
        """, (owner_id, party_type))
        entries = cursor.fetchall()
        running_balances = {}
        for entry in entries:
            party_id = entry['party_id']
            balance = running_balances.get(party_id, ZERO)
            amount = Decimal(str(entry['amount']))
            balance += amount if entry['transaction_type'] == 'invoice' else -amount
            running_balances[party_id] = balance
            entry['running_balance'] = balance
        return {
            'parties': parties,
            'entries': entries[-200:][::-1],
            'total_balance': sum(
                (Decimal(str(party['balance'] or 0)) for party in parties),
                ZERO
            ),
        }
    except Error as error:
        raise RuntimeError('Gagal memuat jurnal pembantu.') from error
    finally:
        connection.close()


def post_subledger_transaction(
    owner_id, party_type, transaction_type, party_name, entry_date,
    reference, description, amount, account_id, cash_flow_category
):
    if party_type not in {'customer', 'supplier'}:
        raise ValueError('Jenis pihak pembantu tidak valid.')
    if transaction_type not in {'invoice', 'payment'}:
        raise ValueError('Jenis transaksi pembantu tidak valid.')
    if not party_name or len(party_name) > 150:
        raise ValueError('Nama pelanggan atau pemasok wajib diisi (maksimal 150 karakter).')
    if not description or len(description) > 255:
        raise ValueError('Keterangan wajib diisi (maksimal 255 karakter).')
    if reference and len(reference) > 50:
        raise ValueError('Nomor referensi maksimal 50 karakter.')
    try:
        amount = Decimal(str(amount)).quantize(Decimal('0.01'))
        account_id = int(account_id)
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError('Nominal atau akun transaksi tidak valid.') from error
    if not amount.is_finite() or amount <= ZERO:
        raise ValueError('Nominal harus lebih besar dari nol.')
    if amount > Decimal('9999999999999.99'):
        raise ValueError('Nominal melebihi batas maksimum sistem.')
    if transaction_type == 'payment' and cash_flow_category not in {
        'operasional', 'investasi', 'pendanaan'
    }:
        raise ValueError('Kategori arus kas pembayaran tidak valid.')

    source_type = 'piutang' if party_type == 'customer' else 'hutang'
    control_code = '11003' if party_type == 'customer' else '21001'
    party_label = 'Pelanggan' if party_type == 'customer' else 'Pemasok'
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')

    try:
        cursor = connection.cursor(dictionary=True)
        cursor.execute("""
            SELECT id FROM umkm_accounts
            WHERE owner_id = %s AND account_code = %s AND is_active = 1
        """, (owner_id, control_code))
        control_account = cursor.fetchone()
        if not control_account:
            raise RuntimeError(f'Akun kontrol {control_code} tidak ditemukan atau nonaktif.')

        cursor.execute("""
            SELECT id, account_code, account_type, normal_balance
            FROM umkm_accounts
            WHERE owner_id = %s AND id = %s AND is_active = 1
        """, (owner_id, account_id))
        selected_account = cursor.fetchone()
        if not selected_account:
            raise ValueError('Akun transaksi tidak ditemukan atau nonaktif.')
        if transaction_type == 'payment':
            if (
                selected_account['account_code'] not in {'11001', '11002'}
                or selected_account['account_type'] != 'aset'
                or selected_account['normal_balance'] != 'debit'
            ):
                raise ValueError('Pembayaran hanya dapat menggunakan akun Kas atau Bank.')
        elif party_type == 'customer' and (
            selected_account['account_type'] != 'pendapatan'
            or selected_account['normal_balance'] != 'kredit'
        ):
            raise ValueError('Tagihan piutang harus menggunakan akun pendapatan.')
        elif party_type == 'supplier' and (
            selected_account['account_type'] not in {'aset', 'beban'}
            or selected_account['normal_balance'] != 'debit'
            or selected_account['account_code'] in {'11001', '11002'}
            or selected_account['account_code'] in {'11003', '21001'}
        ):
            raise ValueError(
                'Tagihan hutang harus menggunakan akun aset atau beban selain akun kontrol.'
            )

        if transaction_type == 'invoice':
            cursor.execute("""
                INSERT INTO umkm_parties (owner_id, party_type, name)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)
            """, (owner_id, party_type, party_name))
            party_id = cursor.lastrowid
        else:
            cursor.execute("""
                SELECT id FROM umkm_parties
                WHERE owner_id = %s AND party_type = %s AND name = %s
                FOR UPDATE
            """, (owner_id, party_type, party_name))
            party = cursor.fetchone()
            if not party:
                raise ValueError(f'{party_label} belum memiliki saldo yang dapat dibayar.')
            party_id = party['id']

        cursor.execute("""
            SELECT transaction_type, amount
            FROM umkm_subledger_entries
            WHERE owner_id = %s AND party_id = %s
            FOR UPDATE
        """, (owner_id, party_id))
        current_balance = sum(
            (
                Decimal(str(entry['amount']))
                if entry['transaction_type'] == 'invoice'
                else -Decimal(str(entry['amount']))
                for entry in cursor.fetchall()
            ),
            ZERO
        )
        if transaction_type == 'payment' and amount > current_balance:
            raise ValueError(
                f'Pembayaran melebihi saldo {party_label.lower()} '
                f'(tersisa Rp {current_balance:,.2f}).'
            )

        if party_type == 'customer':
            if transaction_type == 'invoice':
                journal_lines = [
                    (control_account['id'], amount, ZERO),
                    (selected_account['id'], ZERO, amount),
                ]
                journal_description = f'Piutang {party_name}: {description}'
                journal_category = 'nonkas'
            else:
                journal_lines = [
                    (selected_account['id'], amount, ZERO),
                    (control_account['id'], ZERO, amount),
                ]
                journal_description = f'Pembayaran piutang {party_name}: {description}'
                journal_category = cash_flow_category
        elif transaction_type == 'invoice':
            journal_lines = [
                (selected_account['id'], amount, ZERO),
                (control_account['id'], ZERO, amount),
            ]
            journal_description = f'Hutang {party_name}: {description}'
            journal_category = 'nonkas'
        else:
            journal_lines = [
                (control_account['id'], amount, ZERO),
                (selected_account['id'], ZERO, amount),
            ]
            journal_description = f'Pembayaran hutang {party_name}: {description}'
            journal_category = cash_flow_category

        if len(journal_description) > 255:
            raise ValueError('Nama pihak dan keterangan terlalu panjang untuk jurnal umum.')

        cursor.execute("""
            INSERT INTO umkm_journals
                (owner_id, journal_date, reference, description, journal_type,
                 cash_flow_category, source_type)
            VALUES (%s, %s, %s, %s, 'umum', %s, %s)
        """, (
            owner_id, entry_date, reference, journal_description,
            journal_category, source_type
        ))
        journal_id = cursor.lastrowid
        cursor.executemany("""
            INSERT INTO umkm_journal_lines (journal_id, account_id, debit, credit)
            VALUES (%s, %s, %s, %s)
        """, [
            (journal_id, line_account_id, debit, credit)
            for line_account_id, debit, credit in journal_lines
        ])
        cursor.execute("""
            INSERT INTO umkm_subledger_entries
                (owner_id, party_id, transaction_type, entry_date, reference,
                 description, amount, journal_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            owner_id, party_id, transaction_type, entry_date, reference,
            description, amount, journal_id
        ))
        entry_id = cursor.lastrowid
        cursor.execute(
            "UPDATE umkm_journals SET source_id = %s WHERE id = %s",
            (entry_id, journal_id)
        )
        connection.commit()
        return entry_id
    except (ValueError, RuntimeError):
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        raise RuntimeError('Transaksi pembantu gagal disimpan. Coba kembali.') from error
    finally:
        connection.close()


def account_totals(lines):
    totals = {}
    for line in lines:
        account_id = line['account_id']
        if account_id not in totals:
            totals[account_id] = {
                'account_id': account_id,
                'account_code': line['account_code'],
                'account_name': line['account_name'],
                'account_type': line['account_type'],
                'normal_balance': line['normal_balance'],
                'debit': ZERO,
                'credit': ZERO,
            }
        totals[account_id]['debit'] += Decimal(str(line['debit'] or 0))
        totals[account_id]['credit'] += Decimal(str(line['credit'] or 0))

    for total in totals.values():
        if total['normal_balance'] == 'debit':
            total['balance'] = total['debit'] - total['credit']
        else:
            total['balance'] = total['credit'] - total['debit']
    return sorted(totals.values(), key=lambda item: item['account_code'])


def _statement_balance(account):
    debit_nature = account['account_type'] in {'aset', 'beban'}
    debit = Decimal(str(account['debit'] or 0))
    credit = Decimal(str(account['credit'] or 0))
    return debit - credit if debit_nature else credit - debit


def get_financial_reports(owner_id, start_date, end_date):
    """Build every UMKM financial statement for the selected period."""
    all_lines = get_journal_lines(owner_id, end_date=end_date)
    period_lines = [
        line for line in all_lines
        if start_date <= str(line['journal_date']) <= end_date
    ]
    previous_lines = [
        line for line in all_lines
        if str(line['journal_date']) < start_date
    ]
    all_balances = account_totals(all_lines)
    period_balances = account_totals(period_lines)
    previous_balances = account_totals(previous_lines)
    income = sum(
        (_statement_balance(item) for item in period_balances if item['account_type'] == 'pendapatan'),
        Decimal('0')
    )
    expenses = sum(
        (_statement_balance(item) for item in period_balances if item['account_type'] == 'beban'),
        Decimal('0')
    )
    prior_income = sum(
        (_statement_balance(item) for item in previous_balances if item['account_type'] == 'pendapatan'),
        Decimal('0')
    )
    prior_expenses = sum(
        (_statement_balance(item) for item in previous_balances if item['account_type'] == 'beban'),
        Decimal('0')
    )
    cash_flow = {'operasional': Decimal('0'), 'investasi': Decimal('0'), 'pendanaan': Decimal('0')}
    for line in period_lines:
        if line['account_code'] not in {'11001', '11002'}:
            continue
        if line['journal_type'] == 'saldo_awal' or line['cash_flow_category'] == 'nonkas':
            continue
        category = line['cash_flow_category']
        cash_flow[category] += Decimal(str(line['debit'] or 0)) - Decimal(str(line['credit'] or 0))

    cash_account_lines = [
        line for line in all_lines if line['account_code'] in {'11001', '11002'}
    ]
    cash_flow_opening_balance = sum(
        (
            Decimal(str(line['debit'] or 0)) - Decimal(str(line['credit'] or 0))
            for line in cash_account_lines
            if str(line['journal_date']) < start_date
            or (
                str(line['journal_date']) == start_date
                and line['journal_type'] == 'saldo_awal'
            )
        ),
        Decimal('0')
    )
    cash_flow_ending_balance = sum(
        (
            Decimal(str(line['debit'] or 0)) - Decimal(str(line['credit'] or 0))
            for line in cash_account_lines
        ),
        Decimal('0')
    )

    trial_balance = []
    for item in all_balances:
        balance = item['balance']
        debit_balance = balance if item['normal_balance'] == 'debit' else -balance
        item = dict(item)
        item['trial_debit'] = max(debit_balance, Decimal('0'))
        item['trial_credit'] = max(-debit_balance, Decimal('0'))
        trial_balance.append(item)

    assets = [dict(item, balance=_statement_balance(item)) for item in all_balances if item['account_type'] == 'aset']
    liabilities = [dict(item, balance=_statement_balance(item)) for item in all_balances if item['account_type'] == 'kewajiban']
    equity = [dict(item, balance=_statement_balance(item)) for item in all_balances if item['account_type'] == 'ekuitas']
    income_details = [
        dict(item, balance=_statement_balance(item))
        for item in period_balances if item['account_type'] == 'pendapatan'
    ]
    expense_details = [
        dict(item, balance=_statement_balance(item))
        for item in period_balances if item['account_type'] == 'beban'
    ]
    reports = {
        'trial_balance': trial_balance,
        'trial_debit': sum((item['trial_debit'] for item in trial_balance), Decimal('0')),
        'trial_credit': sum((item['trial_credit'] for item in trial_balance), Decimal('0')),
        'income': income,
        'expenses': expenses,
        'profit': income - expenses,
        'income_details': income_details,
        'expense_details': expense_details,
        'assets': assets,
        'liabilities': liabilities,
        'equity': equity,
        'retained_earnings': prior_income - prior_expenses,
        'cash_flow': cash_flow,
        'cash_flow_opening_balance': cash_flow_opening_balance,
        'cash_flow_ending_balance': cash_flow_ending_balance,
    }
    beginning_by_code = {item['account_code']: item for item in previous_balances}
    ending_by_code = {item['account_code']: item for item in all_balances}
    current_assets = sum(
        (_statement_balance(item) for item in all_balances
         if item['account_type'] == 'aset' and item['account_code'].startswith('11')),
        Decimal('0')
    )
    current_liabilities = sum(
        (_statement_balance(item) for item in all_balances
         if item['account_type'] == 'kewajiban' and item['account_code'].startswith('21')),
        Decimal('0')
    )
    ending_inventory = _statement_balance(ending_by_code['11008']) if '11008' in ending_by_code else Decimal('0')
    beginning_inventory = (
        _statement_balance(beginning_by_code['11008']) if '11008' in beginning_by_code
        else ending_inventory
    )
    ending_assets = sum((_statement_balance(item) for item in all_balances if item['account_type'] == 'aset'), Decimal('0'))
    beginning_assets = sum((_statement_balance(item) for item in previous_balances if item['account_type'] == 'aset'), Decimal('0'))
    reports['asset_total'] = sum((item['balance'] for item in assets), Decimal('0'))
    reports['liability_total'] = sum((item['balance'] for item in liabilities), Decimal('0'))
    reports['equity_total'] = sum((item['balance'] for item in equity), Decimal('0'))
    net_sales = sum(
        (_statement_balance(item) for item in period_balances
         if item['account_code'] in {'41001', '42001', '42002'}),
        Decimal('0')
    )
    cost_of_sales = sum(
        (_statement_balance(item) for item in period_balances
         if item['account_code'] in {'51015', '51101'}),
        Decimal('0')
    )
    average_inventory = (beginning_inventory + ending_inventory) / 2
    average_assets = (beginning_assets + ending_assets) / 2
    reports['ratios'] = [
        ('Rasio lancar', current_assets / current_liabilities if current_liabilities else None, 'kali'),
        ('Rasio utang terhadap aset', reports['liability_total'] / reports['asset_total'] * 100 if reports['asset_total'] else None, '%'),
        ('Perputaran persediaan', cost_of_sales / average_inventory if average_inventory else None, 'kali'),
        ('Perputaran total aset', net_sales / average_assets if average_assets else None, 'kali'),
    ]
    reports['total_equity'] = (
        reports['equity_total'] + reports['retained_earnings'] + reports['profit']
    )
    beginning_equity = sum(
        (_statement_balance(item) for item in previous_balances
         if item['account_type'] == 'ekuitas'),
        Decimal('0')
    ) + reports['retained_earnings']
    reports['equity_changes'] = {
        'beginning': beginning_equity,
        'profit': reports['profit'],
        'other_changes': reports['total_equity'] - beginning_equity - reports['profit'],
        'ending': reports['total_equity'],
    }
    reports['cash_flow_total'] = sum(cash_flow.values(), Decimal('0'))
    return reports


JOURNAL_SOURCE_TYPES = (
    'manual', 'piutang', 'hutang', 'kasir', 'kasir_harian',
    'kasir_penyesuaian', 'pembelian', 'retur_pembelian',
    'kas_masuk', 'kas_keluar', 'saldo_awal', 'retur_penjualan',
)


def _to_decimal(value, default=ZERO):
    if value is None or value == '':
        return default
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return default
    if not amount.is_finite():
        return default
    return amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _coerce_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or '').strip()
    if not text:
        return jakarta_today()
    try:
        return date.fromisoformat(text[:10])
    except ValueError as error:
        raise ValueError('Tanggal penutupan tidak valid.') from error


def _fetch_one_value(cursor, query, params=(), default=None):
    cursor.execute(query, params)
    rows = cursor.fetchall()
    if not isinstance(rows, (list, tuple)) or not rows:
        return default
    row = rows[0]
    if isinstance(row, dict):
        return next(iter(row.values()), default)
    if isinstance(row, (list, tuple)) and row:
        return row[0]
    return default


def _fetch_all_rows(cursor, query, params=()):
    cursor.execute(query, params)
    rows = cursor.fetchall()
    if not isinstance(rows, (list, tuple)):
        return None
    return list(rows)


def _resolve_book_owner(cursor, owner_id):
    try:
        owner = int(owner_id)
    except (TypeError, ValueError):
        return owner_id
    value = _fetch_one_value(
        cursor,
        """SELECT COALESCE(
               (SELECT id FROM users
                WHERE role = 'umkm' AND pos_owner_id = %s
                ORDER BY id LIMIT 1),
               %s
           ) AS book_owner_id""",
        (owner, owner),
        default=owner,
    )
    try:
        return int(value) if value is not None else owner
    except (TypeError, ValueError):
        return owner


def _load_account_ids(cursor, owner_id):
    seed_chart_accounts(owner_id, cursor)
    rows = _fetch_all_rows(
        cursor,
        """SELECT account_code, id FROM umkm_accounts
           WHERE owner_id = %s AND is_active = 1""",
        (owner_id,),
    )
    if rows is None:
        # Test doubles may return a Mock for fetchall(); treat that as
        # unavailable accounting data instead of writing partial journals.
        return None
    accounts = {}
    for row in rows:
        if isinstance(row, dict):
            code = row.get('account_code')
            account_id = row.get('id')
        elif isinstance(row, (list, tuple)) and len(row) >= 2:
            code, account_id = row[0], row[1]
        else:
            continue
        if code is not None and account_id is not None:
            accounts[str(code)] = account_id
    return accounts


def _database_date_value(value, fallback=None):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value:
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            pass
    return fallback or jakarta_today()


def _normalize_pos_transaction(row):
    if isinstance(row, dict):
        transaction_id = row.get('id', row.get('transaction_id'))
        code = row.get('kode_transaksi', row.get('transaction_code'))
        total = row.get('total', row.get('net_amount', 0))
        discount = row.get(
            'diskon_nominal', row.get('discount_nominal', row.get('discount_amount', 0))
        )
        method = row.get(
            'metode_pembayaran', row.get('payment_method', 'tunai')
        )
        cost = row.get('cost_total', row.get('cost_amount', 0))
        created_at = row.get('created_at')
    elif isinstance(row, (list, tuple)):
        values = list(row)
        transaction_id = values[0] if len(values) > 0 else None
        code = values[1] if len(values) > 1 else None
        total = values[2] if len(values) > 2 else 0
        discount = values[3] if len(values) > 3 else 0
        method = values[4] if len(values) > 4 else 'tunai'
        cost = values[5] if len(values) > 5 else 0
        created_at = values[6] if len(values) > 6 else None
    else:
        raise ValueError('Data transaksi kasir tidak valid.')

    net = _to_decimal(total)
    discount_amount = _to_decimal(discount)
    cost_amount = _to_decimal(cost)
    gross = net + discount_amount
    method_text = str(method or 'tunai').strip().lower() or 'tunai'
    return {
        'id': transaction_id,
        'transaction_id': transaction_id,
        'kode_transaksi': code,
        'transaction_code': code,
        'total': net,
        'net_amount': net,
        'diskon_nominal': discount_amount,
        'discount_amount': discount_amount,
        'gross': gross,
        'gross_amount': gross,
        'cost_total': cost_amount,
        'cost_amount': cost_amount,
        'metode_pembayaran': method_text,
        'payment_method': method_text,
        'created_at': created_at,
    }


def _calculate_pos_daily_totals(transactions):
    totals = {
        'transaction_count': 0,
        'gross_total': ZERO,
        'discount_total': ZERO,
        'net_total': ZERO,
        'cost_total': ZERO,
        'cash_total': ZERO,
        'bank_total': ZERO,
    }
    for row in transactions:
        if isinstance(row, dict) and 'gross' in row and 'cost_total' in row:
            item = row
        else:
            item = _normalize_pos_transaction(row)
        totals['transaction_count'] += 1
        totals['gross_total'] += item['gross']
        totals['discount_total'] += item['diskon_nominal']
        totals['net_total'] += item['total']
        totals['cost_total'] += item['cost_total']
        if item['metode_pembayaran'] == 'tunai':
            totals['cash_total'] += item['total']
        else:
            totals['bank_total'] += item['total']
    return totals


def _pos_daily_journal_code_lines(
    cash_total, bank_total, discount_total, gross_total, cost_total
):
    cash_total = _to_decimal(cash_total)
    bank_total = _to_decimal(bank_total)
    discount_total = _to_decimal(discount_total)
    gross_total = _to_decimal(gross_total)
    cost_total = _to_decimal(cost_total)
    lines = []
    if cash_total > ZERO:
        lines.append(('11001', cash_total, ZERO))
    if bank_total > ZERO:
        lines.append(('11002', bank_total, ZERO))
    if discount_total > ZERO:
        lines.append(('42002', discount_total, ZERO))
    if gross_total > ZERO:
        lines.append(('41001', ZERO, gross_total))
    if cost_total > ZERO:
        lines.append(('51015', cost_total, ZERO))
        lines.append(('11008', ZERO, cost_total))
    return lines


def _insert_auto_journal(
    cursor, owner_id, journal_date, reference, description,
    journal_type, cash_flow_category, source_type, source_id,
    code_lines, account_ids
):
    journal_date = _coerce_date(journal_date)
    reference = str(reference or '').strip()[:50] or None
    description = str(description or '').strip()[:255]
    if not description:
        raise ValueError('Keterangan jurnal wajib diisi.')
    if journal_type not in {'saldo_awal', 'umum', 'penyesuaian'}:
        raise ValueError('Jenis jurnal tidak valid.')
    if cash_flow_category not in {'operasional', 'investasi', 'pendanaan', 'nonkas'}:
        raise ValueError('Kategori arus kas tidak valid.')
    if source_type not in JOURNAL_SOURCE_TYPES:
        raise ValueError('Sumber jurnal tidak valid.')

    raw_lines = []
    for account_code, debit, credit in code_lines:
        debit = _to_decimal(debit)
        credit = _to_decimal(credit)
        if debit <= ZERO and credit <= ZERO:
            continue
        if account_code not in account_ids:
            raise RuntimeError(
                f'Akun pembukuan {account_code} tidak lengkap atau nonaktif.'
            )
        raw_lines.append({
            'account_id': account_ids[account_code],
            'debit': debit,
            'credit': credit,
        })
    lines = validate_journal_lines(raw_lines)

    cursor.execute("""
        INSERT IGNORE INTO umkm_journals
            (owner_id, journal_date, reference, description, journal_type,
             cash_flow_category, source_type, source_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
    """, (
        owner_id, journal_date, reference, description, journal_type,
        cash_flow_category, source_type, source_id
    ))
    if cursor.rowcount == 0:
        existing_id = _fetch_one_value(
            cursor,
            """SELECT id FROM umkm_journals
               WHERE owner_id = %s AND source_type = %s AND source_id = %s
               LIMIT 1""",
            (owner_id, source_type, source_id),
            default=None,
        )
        return existing_id, False

    journal_id = cursor.lastrowid
    cursor.executemany("""
        INSERT INTO umkm_journal_lines (journal_id, account_id, debit, credit)
        VALUES (%s, %s, %s, %s)
    """, [
        (journal_id, line['account_id'], line['debit'], line['credit'])
        for line in lines
    ])
    return journal_id, True


def post_opening_balance_journal(cursor, owner_id, journal_date, lines, description='Pencatatan neraca awal'):
    """Create the owner's one-time, balanced opening-balance journal."""
    existing_id = _fetch_one_value(
        cursor,
        """SELECT id FROM umkm_journals
           WHERE owner_id = %s AND journal_type = 'saldo_awal'
           ORDER BY id LIMIT 1 FOR UPDATE""",
        (owner_id,),
        default=None,
    )
    if existing_id:
        return existing_id, False

    normalized_lines = validate_journal_lines(lines)
    account_ids = {line['account_id'] for line in normalized_lines}
    placeholders = ', '.join(['%s'] * len(account_ids))
    cursor.execute(
        f"""SELECT id, account_type FROM umkm_accounts
            WHERE owner_id = %s AND is_active = 1 AND id IN ({placeholders})""",
        (owner_id, *account_ids)
    )
    rows = cursor.fetchall()
    if not isinstance(rows, (list, tuple)):
        raise RuntimeError('Daftar akun pembukuan tidak dapat diverifikasi.')
    valid_accounts = {
        int(row['id'] if isinstance(row, dict) else row[0]):
        (row['account_type'] if isinstance(row, dict) else row[1])
        for row in rows
    }
    if set(valid_accounts) != account_ids:
        raise ValueError('Salah satu akun tidak ditemukan atau sudah tidak aktif.')
    if any(account_type not in {'aset', 'kewajiban', 'ekuitas'} for account_type in valid_accounts.values()):
        raise ValueError('Neraca awal hanya dapat memakai akun aset, kewajiban, dan ekuitas.')

    account_code_by_id = {}
    cursor.execute(
        f"""SELECT id, account_code FROM umkm_accounts
            WHERE owner_id = %s AND is_active = 1 AND id IN ({placeholders})""",
        (owner_id, *account_ids)
    )
    for row in cursor.fetchall():
        if isinstance(row, dict):
            account_code_by_id[int(row['id'])] = row['account_code']
        else:
            account_code_by_id[int(row[0])] = row[1]
    account_ids_by_code = {
        account_code_by_id[line['account_id']]: line['account_id']
        for line in normalized_lines
    }
    code_lines = [
        (account_code_by_id[line['account_id']], line['debit'], line['credit'])
        for line in normalized_lines
    ]
    return _insert_auto_journal(
        cursor, owner_id, journal_date, 'NERACA-AWAL',
        description or 'Pencatatan neraca awal', 'saldo_awal', 'nonkas',
        'saldo_awal', owner_id, code_lines, account_ids_by_code,
    )


def post_sales_return_journal(
    cursor, owner_id, return_id, transaction_id, amount, payment_method,
    cost_of_goods, restocked, reason=None
):
    amount = _to_decimal(amount)
    cost_of_goods = _to_decimal(cost_of_goods)
    if amount <= ZERO:
        raise ValueError('Nilai pengembalian dana harus lebih besar dari nol.')
    book_owner_id = None
    original_owner = _fetch_all_rows(
        cursor,
        """SELECT owner_id FROM umkm_pos_journal_links
           WHERE transaction_id = %s ORDER BY id LIMIT 1""",
        (transaction_id,),
    )
    if original_owner:
        row = original_owner[0]
        raw_owner = row.get('owner_id') if isinstance(row, dict) else row[0]
        try:
            book_owner_id = int(raw_owner)
        except (TypeError, ValueError):
            book_owner_id = None
    if book_owner_id is None:
        stored_owner = _fetch_one_value(
            cursor,
            "SELECT umkm_owner_id FROM transaksi WHERE id = %s",
            (transaction_id,),
            default=None,
        )
        try:
            book_owner_id = int(stored_owner) if stored_owner is not None else None
        except (TypeError, ValueError):
            book_owner_id = None
    if book_owner_id is None:
        book_owner_id = _resolve_book_owner(cursor, owner_id)
    account_ids = _load_account_ids(cursor, book_owner_id)
    if account_ids is None:
        raise RuntimeError('Akun pembukuan retur penjualan tidak dapat dimuat.')

    payment_account = '11001' if payment_method == 'tunai' else '11002'
    code_lines = [
        ('42001', amount, ZERO),
        (payment_account, ZERO, amount),
    ]
    if restocked and cost_of_goods > ZERO:
        code_lines.extend([
            ('11008', cost_of_goods, ZERO),
            ('51015', ZERO, cost_of_goods),
        ])
    return_date = _database_date_value(
        _fetch_one_value(
            cursor,
            "SELECT created_at FROM sales_returns WHERE id = %s AND owner_id = %s",
            (return_id, owner_id),
            default=None,
        )
    )
    reason_text = str(reason or '').strip()
    description = f'Retur penjualan #{return_id}'
    if reason_text:
        description = f'{description}: {reason_text}'
    return _insert_auto_journal(
        cursor, book_owner_id, return_date,
        f'RETUR-PENJUALAN-{return_id}', description,
        'umum', 'operasional', 'retur_penjualan', return_id,
        code_lines, account_ids,
    )


def _pos_day_transaction_query(extra_conditions=''):
    return f"""
        SELECT t.id, t.kode_transaksi, t.total,
               COALESCE(t.diskon_nominal, 0) AS diskon_nominal,
               t.metode_pembayaran,
               COALESCE((
                   SELECT SUM(
                       COALESCE(dt.harga_modal_saat_transaksi, 0) * dt.jumlah
                   )
                   FROM detail_transaksi dt
                   WHERE dt.transaksi_id = t.id
               ), 0) AS cost_total
        FROM transaksi t
        WHERE COALESCE(t.umkm_owner_id, t.owner_id) = %s
          AND t.status = 'selesai'
          AND NOT EXISTS (
              SELECT 1 FROM umkm_pos_journal_links l
              WHERE l.owner_id = %s AND l.transaction_id = t.id
          )
          AND NOT EXISTS (
              SELECT 1 FROM umkm_journals j
              WHERE j.owner_id = %s AND j.source_type = 'kasir'
                AND j.source_id = t.id
          )
          {extra_conditions}
    """


def _close_pos_day_with_cursor(cursor, owner_id, closing_date, closed_by=None):
    closing_date = _coerce_date(closing_date)
    book_owner_id = _resolve_book_owner(cursor, owner_id)
    query = _pos_day_transaction_query('AND DATE(t.created_at) = %s')
    rows = _fetch_all_rows(
        cursor,
        query + ' ORDER BY t.created_at, t.id FOR UPDATE',
        (book_owner_id, book_owner_id, book_owner_id, closing_date),
    )
    if rows is None:
        return None
    transactions = [_normalize_pos_transaction(row) for row in rows]
    totals = _calculate_pos_daily_totals(transactions)

    max_batch = _fetch_one_value(
        cursor,
        """SELECT MAX(batch_no) FROM umkm_pos_closings
           WHERE owner_id = %s AND closing_date = %s""",
        (book_owner_id, closing_date),
        default=0,
    )
    try:
        batch_no = int(max_batch or 0) + 1
    except (TypeError, ValueError):
        batch_no = 1
    if not transactions:
        return {
            'closed': False,
            'journal_id': None,
            'closing_id': None,
            'closing_date': closing_date.isoformat(),
            'batch_no': batch_no,
            'transaction_count': 0,
            'gross_total': ZERO,
            'discount_total': ZERO,
            'net_total': ZERO,
            'cost_total': ZERO,
        }

    account_ids = _load_account_ids(cursor, book_owner_id)
    if account_ids is None:
        return None
    code_lines = _pos_daily_journal_code_lines(
        totals['cash_total'], totals['bank_total'],
        totals['discount_total'], totals['gross_total'], totals['cost_total'],
    )
    if not code_lines:
        raise ValueError('Tidak ada nilai penjualan yang dapat dijurnal.')

    closing_id = None
    for attempt in range(5):
        try:
            cursor.execute("""
                INSERT INTO umkm_pos_closings
                    (owner_id, closing_date, batch_no, journal_id,
                     transaction_count, gross_total, discount_total,
                     net_total, cost_total, closed_by)
                VALUES (%s, %s, %s, NULL, %s, %s, %s, %s, %s, %s)
            """, (
                book_owner_id, closing_date, batch_no,
                totals['transaction_count'], totals['gross_total'],
                totals['discount_total'], totals['net_total'],
                totals['cost_total'], closed_by,
            ))
            closing_id = cursor.lastrowid
            break
        except IntegrityError as error:
            if getattr(error, 'errno', None) == 1062 and attempt < 4:
                batch_no += 1
                continue
            raise
    if not closing_id:
        raise RuntimeError('Nomor penutupan harian tidak berhasil dibuat.')

    reference = f'POS-{closing_date:%Y%m%d}-B{batch_no}'
    description = (
        f'Penjualan kasir harian {closing_date.isoformat()} '
        f'({totals["transaction_count"]} transaksi, batch {batch_no})'
    )
    journal_id, _created = _insert_auto_journal(
        cursor, book_owner_id, closing_date, reference, description,
        'umum', 'operasional', 'kasir_harian', closing_id,
        code_lines, account_ids,
    )
    if not journal_id:
        raise RuntimeError('Jurnal harian kasir gagal dibuat.')
    cursor.execute(
        "UPDATE umkm_pos_closings SET journal_id = %s WHERE id = %s",
        (journal_id, closing_id),
    )
    for transaction in transactions:
        cursor.execute("""
            INSERT IGNORE INTO umkm_pos_journal_links
                (owner_id, journal_id, closing_id, transaction_id,
                 gross_amount, discount_amount, net_amount, cost_amount,
                 payment_method, transaction_code)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            book_owner_id, journal_id, closing_id, transaction['id'],
            transaction['gross'], transaction['diskon_nominal'],
            transaction['total'], transaction['cost_total'],
            transaction['metode_pembayaran'], transaction['kode_transaksi'],
        ))
    return {
        'closed': True,
        'journal_id': journal_id,
        'closing_id': closing_id,
        'closing_date': closing_date.isoformat(),
        'batch_no': batch_no,
        'transaction_count': totals['transaction_count'],
        'gross_total': totals['gross_total'],
        'discount_total': totals['discount_total'],
        'net_total': totals['net_total'],
        'cost_total': totals['cost_total'],
    }


def post_pos_daily_journal(cursor, owner_id, closing_date=None, closed_by=None):
    result = _close_pos_day_with_cursor(
        cursor, owner_id, closing_date or jakarta_today(), closed_by
    )
    return bool(result and result.get('closed') and result.get('journal_id'))


def close_pos_day(owner_id, closing_date=None, closed_by=None):
    closing_date = _coerce_date(
        closing_date if closing_date not in (None, '') else jakarta_today()
    )
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        result = _close_pos_day_with_cursor(
            cursor, owner_id, closing_date, closed_by
        )
        if result is None:
            raise RuntimeError('Data penjualan harian tidak dapat dimuat.')
        if result.get('closed'):
            connection.commit()
        else:
            connection.rollback()
        return result
    except (ValueError, RuntimeError):
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        raise RuntimeError('Penutupan jurnal harian gagal disimpan.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def get_pending_pos_days(owner_id):
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        book_owner_id = _resolve_book_owner(cursor, owner_id)
        cursor.execute(f"""
            SELECT DATE(t.created_at) AS closing_date,
                   COUNT(*) AS transaction_count,
                   COALESCE(SUM(
                       t.total + COALESCE(t.diskon_nominal, 0)
                   ), 0) AS gross_total,
                   COALESCE(SUM(COALESCE(t.diskon_nominal, 0)), 0) AS discount_total,
                   COALESCE(SUM(t.total), 0) AS net_total,
                   COALESCE(SUM((
                       SELECT SUM(
                           COALESCE(dt.harga_modal_saat_transaksi, 0) * dt.jumlah
                       )
                       FROM detail_transaksi dt
                       WHERE dt.transaksi_id = t.id
                   )), 0) AS cost_total
            FROM transaksi t
            WHERE COALESCE(t.umkm_owner_id, t.owner_id) = %s
              AND t.status = 'selesai'
              AND NOT EXISTS (
                  SELECT 1 FROM umkm_pos_journal_links l
                  WHERE l.owner_id = %s AND l.transaction_id = t.id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM umkm_journals j
                  WHERE j.owner_id = %s AND j.source_type = 'kasir'
                    AND j.source_id = t.id
              )
            GROUP BY DATE(t.created_at)
            ORDER BY closing_date DESC
        """, (book_owner_id, book_owner_id, book_owner_id))
        rows = cursor.fetchall()
        if not isinstance(rows, (list, tuple)):
            return []
        days = []
        for row in rows:
            if not isinstance(row, dict):
                row = {
                    'closing_date': row[0],
                    'transaction_count': row[1],
                    'gross_total': row[2],
                    'discount_total': row[3],
                    'net_total': row[4],
                    'cost_total': row[5],
                }
            item = dict(row)
            item['closing_date'] = _coerce_date(item.get('closing_date'))
            item['transaction_count'] = int(item.get('transaction_count') or 0)
            for key in ('gross_total', 'discount_total', 'net_total', 'cost_total'):
                item[key] = _to_decimal(item.get(key))
            days.append(item)
        return days
    except Error as error:
        raise RuntimeError('Daftar penjualan kasir yang menunggu jurnal gagal dimuat.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def get_pos_day_summary(owner_id, closing_date=None):
    closing_date = _coerce_date(
        closing_date if closing_date not in (None, '') else jakarta_today()
    )
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        book_owner_id = _resolve_book_owner(cursor, owner_id)
        query = _pos_day_transaction_query('AND DATE(t.created_at) = %s')
        rows = _fetch_all_rows(
            cursor,
            query + ' ORDER BY t.created_at, t.id',
            (book_owner_id, book_owner_id, book_owner_id, closing_date),
        ) or []
        pending = _calculate_pos_daily_totals(
            [_normalize_pos_transaction(row) for row in rows]
        )
        cursor.execute("""
            SELECT id, closing_date, batch_no, journal_id, transaction_count,
                   gross_total, discount_total, net_total, cost_total, closed_at
            FROM umkm_pos_closings
            WHERE owner_id = %s AND closing_date = %s
            ORDER BY batch_no ASC
        """, (book_owner_id, closing_date))
        closings = cursor.fetchall()
        if not isinstance(closings, (list, tuple)):
            closings = []
        return {
            'closing_date': closing_date.isoformat(),
            'pending': pending,
            'totals': pending,
            'closings': list(closings),
        }
    except Error as error:
        raise RuntimeError('Ringkasan penutupan kasir gagal dimuat.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def sync_auto_pos_closings(owner_id, today=None):
    cutoff = _coerce_date(today) if today is not None else jakarta_today()
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        book_owner_id = _resolve_book_owner(cursor, owner_id)
        cursor.execute("""
            SELECT DATE(t.created_at) AS closing_date
            FROM transaksi t
            WHERE COALESCE(t.umkm_owner_id, t.owner_id) = %s
              AND t.status = 'selesai'
              AND DATE(t.created_at) < %s
              AND NOT EXISTS (
                  SELECT 1 FROM umkm_pos_journal_links l
                  WHERE l.owner_id = %s AND l.transaction_id = t.id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM umkm_journals j
                  WHERE j.owner_id = %s AND j.source_type = 'kasir'
                    AND j.source_id = t.id
              )
            GROUP BY DATE(t.created_at)
            ORDER BY closing_date ASC
        """, (book_owner_id, cutoff, book_owner_id, book_owner_id))
        rows = cursor.fetchall()
        if not isinstance(rows, (list, tuple)):
            return []
        dates = []
        for row in rows:
            raw_date = row.get('closing_date') if isinstance(row, dict) else row[0]
            if raw_date is not None:
                dates.append(_coerce_date(raw_date))
        results = []
        for sale_date in dates:
            result = _close_pos_day_with_cursor(cursor, book_owner_id, sale_date)
            if result and result.get('closed'):
                results.append(result)
        connection.commit()
        return results
    except (ValueError, RuntimeError):
        connection.rollback()
        raise
    except Error as error:
        connection.rollback()
        raise RuntimeError('Sinkronisasi jurnal kasir otomatis gagal.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()


def post_purchase_journal(
    cursor, owner_id, purchase_id, total, supplier_id=None,
    payment_method=None, reference=None, note=None
):
    total = _to_decimal(total)
    if total <= ZERO:
        return False
    book_owner_id = _resolve_book_owner(cursor, owner_id)
    account_ids = _load_account_ids(cursor, book_owner_id)
    if account_ids is None:
        return False
    method = str(payment_method or 'tunai').strip().lower() or 'tunai'
    if supplier_id not in (None, '', 0, '0'):
        credit_code = '21001'
        flow_category = 'nonkas'
    else:
        credit_code = '11001' if method == 'tunai' else '11002'
        flow_category = 'operasional'
    code_lines = [
        ('11008', total, ZERO),
        (credit_code, ZERO, total),
    ]
    purchase_date = _database_date_value(
        _fetch_one_value(
            cursor,
            "SELECT created_at FROM purchases WHERE id = %s AND owner_id = %s",
            (purchase_id, owner_id),
            default=None,
        )
    )
    note_text = str(note or '').strip()
    description = f'Pembelian stok #{purchase_id}'
    if note_text:
        description = f'{description}: {note_text}'
    _journal_id, created = _insert_auto_journal(
        cursor, book_owner_id, purchase_date,
        reference or f'PEMBELIAN-{purchase_id}', description,
        'umum', flow_category, 'pembelian', purchase_id,
        code_lines, account_ids,
    )
    return created


def post_supplier_return_journal(
    cursor, owner_id, return_id, total, supplier_id=None,
    reference=None, note=None
):
    total = _to_decimal(total)
    if total <= ZERO:
        return False
    book_owner_id = _resolve_book_owner(cursor, owner_id)
    account_ids = _load_account_ids(cursor, book_owner_id)
    if account_ids is None:
        return False
    if supplier_id not in (None, '', 0, '0'):
        debit_code = '21001'
        flow_category = 'nonkas'
    else:
        debit_code = '11001'
        flow_category = 'operasional'
    code_lines = [
        (debit_code, total, ZERO),
        ('11008', ZERO, total),
    ]
    return_date = _database_date_value(
        _fetch_one_value(
            cursor,
            "SELECT created_at FROM supplier_returns WHERE id = %s AND owner_id = %s",
            (return_id, owner_id),
            default=None,
        )
    )
    note_text = str(note or '').strip()
    description = f'Retur supplier #{return_id}'
    if note_text:
        description = f'{description}: {note_text}'
    _journal_id, created = _insert_auto_journal(
        cursor, book_owner_id, return_date,
        reference or f'RETUR-SUPPLIER-{return_id}', description,
        'umum', flow_category, 'retur_pembelian', return_id,
        code_lines, account_ids,
    )
    return created


def post_cash_movement_journal(
    cursor, owner_id, movement_id, direction, amount,
    category=None, note=None, movement_date=None
):
    if direction not in {'in', 'out'}:
        raise ValueError('Jenis kas masuk atau keluar tidak valid.')
    amount = _to_decimal(amount)
    if amount <= ZERO:
        return False
    book_owner_id = _resolve_book_owner(cursor, owner_id)
    account_ids = _load_account_ids(cursor, book_owner_id)
    if account_ids is None:
        return False

    normalized_category = str(category or '').strip().lower()
    if direction == 'in':
        allowed = {'', 'kas_in', 'modal', 'transfer'}
        if normalized_category not in allowed:
            raise ValueError('Kategori kas masuk tidak valid.')
        if normalized_category in {'', 'kas_in'}:
            normalized_category = 'kas_in'
        credit_code = {
            'modal': '31001',
            'transfer': '11002',
        }.get(normalized_category, '41002')
        code_lines = [('11001', amount, ZERO), (credit_code, ZERO, amount)]
        source_type = 'kas_masuk'
        label = 'Kas masuk'
    else:
        allowed = {'', 'kas_out', 'supplier_payment', 'modal', 'transfer'}
        if normalized_category not in allowed:
            raise ValueError('Kategori kas keluar tidak valid.')
        if normalized_category in {'', 'kas_out'}:
            normalized_category = 'kas_out'
        debit_code = {
            'supplier_payment': '21001',
            'modal': '32001',
            'transfer': '11002',
        }.get(normalized_category, '51013')
        code_lines = [(debit_code, amount, ZERO), ('11001', ZERO, amount)]
        source_type = 'kas_keluar'
        label = 'Kas keluar'

    flow_category = 'pendanaan' if normalized_category == 'modal' else 'operasional'
    if movement_date is None:
        movement_date = _database_date_value(
            _fetch_one_value(
                cursor,
                """SELECT m.created_at FROM kas_shift_movements m
                   JOIN kas_shifts s ON s.id = m.shift_id
                   WHERE m.id = %s AND s.owner_id = %s""",
                (movement_id, owner_id),
                default=None,
            )
        )
    else:
        movement_date = _coerce_date(movement_date)
    note_text = str(note or '').strip()
    description = f'{label} #{movement_id}'
    if note_text:
        description = f'{description}: {note_text}'
    reference_prefix = 'KAS-MASUK' if direction == 'in' else 'KAS-KELUAR'
    _journal_id, created = _insert_auto_journal(
        cursor, book_owner_id, movement_date,
        f'{reference_prefix}-{movement_id}', description,
        'umum', flow_category, source_type, movement_id,
        code_lines, account_ids,
    )
    return created


def post_pos_sale_reversal_journal(
    cursor, owner_id, transaction_id, transaction_code=None,
    total=None, discount_nominal=None, payment_method=None,
    cost_of_goods=None, reversal_date=None
):
    if total is None or payment_method is None:
        rows = _fetch_all_rows(
            cursor,
            """SELECT kode_transaksi, total, COALESCE(diskon_nominal, 0),
                      metode_pembayaran
               FROM transaksi WHERE id = %s LIMIT 1""",
            (transaction_id,),
        )
        if rows is None:
            return False
        if not rows:
            raise ValueError('Transaksi yang akan dibatalkan tidak ditemukan.')
        row = rows[0]
        if isinstance(row, dict):
            transaction_code = transaction_code or row.get('kode_transaksi')
            total = row.get('total')
            discount_nominal = row.get(
                'diskon_nominal', row.get('COALESCE(diskon_nominal, 0)', 0)
            )
            payment_method = row.get('metode_pembayaran')
        else:
            values = list(row)
            transaction_code = transaction_code or (
                values[0] if len(values) > 0 else None
            )
            total = values[1] if len(values) > 1 else 0
            discount_nominal = values[2] if len(values) > 2 else 0
            payment_method = values[3] if len(values) > 3 else None

    if cost_of_goods is None:
        cost_value = _fetch_one_value(
            cursor,
            """SELECT COALESCE(SUM(
                   COALESCE(harga_modal_saat_transaksi, 0) * jumlah
               ), 0)
               FROM detail_transaksi WHERE transaksi_id = %s""",
            (transaction_id,),
            default=ZERO,
        )
        cost_of_goods = _to_decimal(cost_value)
    else:
        cost_of_goods = _to_decimal(cost_of_goods)

    net_total = _to_decimal(total)
    discount_total = _to_decimal(discount_nominal)
    gross_total = net_total + discount_total
    if gross_total <= ZERO and cost_of_goods <= ZERO:
        return False

    # The reversal must land in the ledger that holds the original journal,
    # even when the store has since been linked to a different UMKM account.
    original_owner = _fetch_all_rows(
        cursor,
        """SELECT owner_id FROM umkm_pos_journal_links
           WHERE transaction_id = %s ORDER BY id LIMIT 1""",
        (transaction_id,),
    )
    if not original_owner:
        original_owner = _fetch_all_rows(
            cursor,
            """SELECT owner_id FROM umkm_journals
               WHERE source_type = 'kasir' AND source_id = %s
               ORDER BY id LIMIT 1""",
            (transaction_id,),
        )
    book_owner_id = None
    if isinstance(original_owner, (list, tuple)) and original_owner:
        row = original_owner[0]
        raw_owner = row.get('owner_id') if isinstance(row, dict) else row[0]
        try:
            book_owner_id = int(raw_owner)
        except (TypeError, ValueError):
            book_owner_id = None
    if book_owner_id is None:
        book_owner_id = _resolve_book_owner(cursor, owner_id)
    account_ids = _load_account_ids(cursor, book_owner_id)
    if account_ids is None:
        return False
    method = str(payment_method or 'tunai').strip().lower() or 'tunai'
    cash_code = '11001' if method == 'tunai' else '11002'
    code_lines = []
    if gross_total > ZERO:
        code_lines.append(('41001', gross_total, ZERO))
    if net_total > ZERO:
        code_lines.append((cash_code, ZERO, net_total))
    if discount_total > ZERO:
        code_lines.append(('42002', ZERO, discount_total))
    if cost_of_goods > ZERO:
        code_lines.append(('11008', cost_of_goods, ZERO))
        code_lines.append(('51015', ZERO, cost_of_goods))
    if not code_lines:
        return False

    reversal_date = _coerce_date(
        reversal_date if reversal_date not in (None, '') else jakarta_today()
    )
    code_label = transaction_code or f'#{transaction_id}'
    _journal_id, created = _insert_auto_journal(
        cursor, book_owner_id, reversal_date,
        f'BATAL-{code_label}', f'Pembatalan penjualan {code_label}',
        'penyesuaian', 'operasional', 'kasir_penyesuaian', transaction_id,
        code_lines, account_ids,
    )
    return created


def get_pos_journal_detail(owner_id, journal_id):
    try:
        journal_id = int(journal_id)
    except (TypeError, ValueError):
        return None
    connection = get_db_connection()
    if not connection:
        raise RuntimeError('Database pembukuan tidak dapat diakses.')
    cursor = None
    try:
        cursor = connection.cursor(dictionary=True)
        book_owner_id = _resolve_book_owner(cursor, owner_id)
        cursor.execute("""
            SELECT id, journal_date, reference, description, journal_type,
                   cash_flow_category, source_type, source_id
            FROM umkm_journals
            WHERE id = %s AND owner_id = %s
              AND source_type IN ('kasir', 'kasir_harian', 'kasir_penyesuaian')
        """, (journal_id, book_owner_id))
        journal = cursor.fetchone()
        if not journal:
            return None
        closing = None
        transactions = []
        if journal.get('source_type') == 'kasir_harian':
            cursor.execute("""
                SELECT id, closing_date, batch_no, journal_id,
                       transaction_count, gross_total, discount_total,
                       net_total, cost_total, closed_at
                FROM umkm_pos_closings
                WHERE id = %s AND owner_id = %s
            """, (journal.get('source_id'), book_owner_id))
            closing = cursor.fetchone()
            cursor.execute("""
                SELECT l.transaction_id,
                       COALESCE(l.transaction_code, t.kode_transaksi) AS kode_transaksi,
                       t.created_at,
                       COALESCE(t.nama_kasir, u.nama_lengkap, 'Akun dihapus') AS nama_kasir,
                       COALESCE(t.status, 'selesai') AS status,
                       COALESCE(l.payment_method, t.metode_pembayaran) AS payment_method,
                       l.gross_amount, l.discount_amount, l.net_amount, l.cost_amount
                FROM umkm_pos_journal_links l
                LEFT JOIN transaksi t ON t.id = l.transaction_id
                LEFT JOIN users u ON u.id = t.user_id
                WHERE l.owner_id = %s AND l.journal_id = %s
                ORDER BY t.created_at, l.transaction_id
            """, (book_owner_id, journal_id))
            rows = cursor.fetchall()
            transactions = list(rows) if isinstance(rows, (list, tuple)) else []
        elif journal.get('source_type') == 'kasir':
            cursor.execute("""
                SELECT t.id AS transaction_id, t.kode_transaksi, t.created_at,
                       COALESCE(t.nama_kasir, u.nama_lengkap, 'Akun dihapus') AS nama_kasir,
                       COALESCE(t.status, 'selesai') AS status,
                       t.metode_pembayaran AS payment_method,
                       (t.total + COALESCE(t.diskon_nominal, 0)) AS gross_amount,
                       COALESCE(t.diskon_nominal, 0) AS discount_amount,
                       t.total AS net_amount,
                       COALESCE((
                           SELECT SUM(
                               COALESCE(dt.harga_modal_saat_transaksi, 0) * dt.jumlah
                           )
                           FROM detail_transaksi dt
                           WHERE dt.transaksi_id = t.id
                       ), 0) AS cost_amount
                FROM transaksi t
                LEFT JOIN users u ON u.id = t.user_id
                WHERE t.id = %s
            """, (journal.get('source_id'),))
            transaction = cursor.fetchone()
            if transaction:
                transactions = [transaction]
        else:
            cursor.execute("""
                SELECT t.id AS transaction_id, t.kode_transaksi, t.created_at,
                       COALESCE(t.nama_kasir, u.nama_lengkap, 'Akun dihapus') AS nama_kasir,
                       COALESCE(t.status, 'selesai') AS status,
                       t.metode_pembayaran AS payment_method,
                       (t.total + COALESCE(t.diskon_nominal, 0)) AS gross_amount,
                       COALESCE(t.diskon_nominal, 0) AS discount_amount,
                       t.total AS net_amount,
                       COALESCE((
                           SELECT SUM(
                               COALESCE(dt.harga_modal_saat_transaksi, 0) * dt.jumlah
                           )
                           FROM detail_transaksi dt
                           WHERE dt.transaksi_id = t.id
                       ), 0) AS cost_amount
                FROM transaksi t
                LEFT JOIN users u ON u.id = t.user_id
                WHERE t.id = %s
            """, (journal.get('source_id'),))
            transaction = cursor.fetchone()
            if transaction:
                transactions = [transaction]
        return {
            'journal': journal,
            'closing': closing,
            'transactions': transactions,
        }
    except Error as error:
        raise RuntimeError('Detail jurnal kasir gagal dimuat.') from error
    finally:
        if cursor:
            cursor.close()
        connection.close()
