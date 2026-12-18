"""Formal PDF and Excel exports for the UMKM financial statements."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import partial
from io import BytesIO
from xml.sax.saxutils import escape

from flask import make_response

from app.accounting import get_financial_reports
from app.utils import get_store_settings


MONTHS_ID = [
    'Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni',
    'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember',
]

NAVY = '#17324D'
TEAL = '#0F766E'
SOFT_TEAL = '#E6F4F1'
SLATE = '#64748B'
BORDER = '#CBD5E1'
PALE = '#F5F8FA'


def _decimal(value):
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal('0')


def _parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value)[:10], '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None


def _date_label(value):
    parsed = _parse_date(value)
    if not parsed:
        return str(value)
    return f"{parsed.day:02d} {MONTHS_ID[parsed.month - 1]} {parsed.year}"


def _period_label(start_date, end_date):
    start = _parse_date(start_date)
    end = _parse_date(end_date)
    if start and end:
        if start == end:
            return _date_label(start)
        return f"{_date_label(start)} s.d. {_date_label(end)}"
    return f"{start_date} s.d. {end_date}"


def _currency(value):
    amount = _decimal(value).quantize(Decimal('1'))
    text = f"{abs(amount):,}".replace(',', '.')
    return f"(Rp {text})" if amount < 0 else f"Rp {text}"


def _ratio_value(value):
    if value is None:
        return None
    amount = _decimal(value)
    text = f"{amount:,.2f}"
    return text.replace(',', '|').replace('.', ',').replace('|', '.')


def _identity_lines(settings):
    lines = []
    address = (settings.get('alamat') or '').strip()
    contact = ' | '.join(
        part for part in [
            (settings.get('telepon') or '').strip(),
            (settings.get('email') or '').strip(),
        ] if part
    )
    if address:
        lines.append(address)
    if contact:
        lines.append(contact)
    return lines


def _safe_filename(value):
    return ''.join(char if char.isalnum() or char in '-_' else '_' for char in value)


# ---------------------------------------------------------------------------
# PDF export
# ---------------------------------------------------------------------------

def export_umkm_report_pdf(owner_id, start_date, end_date, prepared_by=None):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas
    from reportlab.platypus import (
        CondPageBreak, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
    )

    reports = get_financial_reports(owner_id, start_date, end_date)
    settings = get_store_settings(owner_id)
    business_name = (settings.get('nama_toko') or 'SICATAT.IN').strip() or 'SICATAT.IN'
    period_label = _period_label(start_date, end_date)
    now = datetime.now()
    generated_at = f"{_date_label(now)}, {now.strftime('%H:%M')}"

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=14 * mm,
        leftMargin=14 * mm,
        topMargin=17 * mm,
        bottomMargin=19 * mm,
        title=f"Laporan Keuangan {business_name}",
        author='SICATAT.IN',
        subject=f"Laporan keuangan periode {period_label}",
        creator='SICATAT.IN',
    )

    sample = getSampleStyleSheet()
    brand_style = ParagraphStyle(
        'UmkmBrand', parent=sample['BodyText'], fontName='Helvetica-Bold',
        fontSize=14, leading=17, textColor=colors.HexColor(NAVY),
    )
    brand_meta_style = ParagraphStyle(
        'UmkmBrandMeta', parent=sample['BodyText'], fontName='Helvetica',
        fontSize=7.2, leading=9.5, textColor=colors.HexColor(SLATE),
    )
    document_title_style = ParagraphStyle(
        'UmkmDocumentTitle', parent=sample['BodyText'], fontName='Helvetica-Bold',
        fontSize=12, leading=15, alignment=TA_RIGHT, textColor=colors.HexColor(NAVY),
    )
    document_meta_style = ParagraphStyle(
        'UmkmDocumentMeta', parent=sample['BodyText'], fontName='Helvetica',
        fontSize=7.2, leading=9.5, alignment=TA_RIGHT, textColor=colors.HexColor(SLATE),
    )
    section_style = ParagraphStyle(
        'UmkmSection', parent=sample['BodyText'], fontName='Helvetica-Bold',
        fontSize=8.2, leading=10, textColor=colors.white,
    )
    table_header_left = ParagraphStyle(
        'UmkmTableHeaderLeft', parent=sample['BodyText'], fontName='Helvetica-Bold',
        fontSize=6.7, leading=8, textColor=colors.white,
    )
    table_header_right = ParagraphStyle(
        'UmkmTableHeaderRight', parent=table_header_left, alignment=TA_RIGHT,
    )
    table_header_center = ParagraphStyle(
        'UmkmTableHeaderCenter', parent=table_header_left, alignment=TA_CENTER,
    )
    cell_style = ParagraphStyle(
        'UmkmCell', parent=sample['BodyText'], fontName='Helvetica',
        fontSize=7.5, leading=9.3, textColor=colors.HexColor(NAVY), wordWrap='CJK',
    )
    cell_right = ParagraphStyle('UmkmCellRight', parent=cell_style, alignment=TA_RIGHT)
    cell_center = ParagraphStyle('UmkmCellCenter', parent=cell_style, alignment=TA_CENTER)
    cell_indent = ParagraphStyle('UmkmCellIndent', parent=cell_style, leftIndent=8)
    cell_muted = ParagraphStyle(
        'UmkmCellMuted', parent=cell_style, textColor=colors.HexColor(SLATE),
    )
    group_style = ParagraphStyle(
        'UmkmGroup', parent=cell_style, fontName='Helvetica-Bold',
        fontSize=7.4, textColor=colors.HexColor(NAVY),
    )
    total_left = ParagraphStyle(
        'UmkmTotalLeft', parent=cell_style, fontName='Helvetica-Bold',
    )
    total_right = ParagraphStyle(
        'UmkmTotalRight', parent=cell_right, fontName='Helvetica-Bold',
    )
    total_white_left = ParagraphStyle(
        'UmkmTotalWhiteLeft', parent=total_left, textColor=colors.white,
    )
    total_white_right = ParagraphStyle(
        'UmkmTotalWhiteRight', parent=total_right, textColor=colors.white,
    )
    kpi_label_style = ParagraphStyle(
        'UmkmKpiLabel', parent=sample['BodyText'], fontName='Helvetica-Bold',
        fontSize=6.3, leading=8, textColor=colors.HexColor(SLATE),
    )
    kpi_value_style = ParagraphStyle(
        'UmkmKpiValue', parent=sample['BodyText'], fontName='Helvetica-Bold',
        fontSize=10.4, leading=12.5, textColor=colors.HexColor(NAVY),
    )
    note_style = ParagraphStyle(
        'UmkmNote', parent=sample['BodyText'], fontName='Helvetica',
        fontSize=6.8, leading=9, textColor=colors.HexColor(SLATE),
    )
    signature_style = ParagraphStyle(
        'UmkmSignature', parent=sample['BodyText'], fontName='Helvetica',
        fontSize=7.5, leading=10, alignment=TA_CENTER, textColor=colors.HexColor(SLATE),
    )
    signature_name_style = ParagraphStyle(
        'UmkmSignatureName', parent=signature_style, fontName='Helvetica-Bold',
        fontSize=8, textColor=colors.HexColor(NAVY),
    )

    page_width = doc.width

    def section_bar(title):
        bar = Table([[Paragraph(escape(title), section_style)]], colWidths=[page_width])
        bar.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(NAVY)),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        return bar

    def identity_block():
        brand_cell = Table(
            [[Paragraph(escape(business_name), brand_style)]]
            + [[Paragraph(escape(line), brand_meta_style)] for line in _identity_lines(settings)],
            colWidths=[page_width * 0.56],
        )
        brand_cell.setStyle(TableStyle([
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ]))
        title_cell = Table(
            [
                [Paragraph('LAPORAN KEUANGAN', document_title_style)],
                [Paragraph(f'Periode: {escape(period_label)}', document_meta_style)],
                [Paragraph(f'Dicetak: {escape(generated_at)}', document_meta_style)],
            ],
            colWidths=[page_width * 0.44],
        )
        title_cell.setStyle(TableStyle([
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ]))
        header = Table(
            [[brand_cell, title_cell]],
            colWidths=[page_width * 0.56, page_width * 0.44],
        )
        header.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
            ('LINEBELOW', (0, 0), (-1, -1), 1.4, colors.HexColor(TEAL)),
        ]))
        return header

    def kpi_card(label, value):
        card = Table(
            [[Paragraph(escape(label.upper()), kpi_label_style)],
             [Paragraph(escape(value), kpi_value_style)]],
            colWidths=[page_width / 3],
        )
        card.setStyle(TableStyle([
            ('LEFTPADDING', (0, 0), (-1, -1), 7),
            ('RIGHTPADDING', (0, 0), (-1, -1), 7),
            ('TOPPADDING', (0, 0), (0, 0), 6),
            ('BOTTOMPADDING', (0, 0), (0, 0), 1),
            ('TOPPADDING', (0, 1), (0, 1), 1),
            ('BOTTOMPADDING', (0, 1), (0, 1), 7),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ]))
        return card

    def summary_table():
        cards = [
            kpi_card('Pendapatan', _currency(reports.get('income'))),
            kpi_card('Beban dan HPP', _currency(reports.get('expenses'))),
            kpi_card('Laba / (Rugi) Bersih', _currency(reports.get('profit'))),
            kpi_card('Total Aset', _currency(reports.get('asset_total'))),
            kpi_card('Total Liabilitas', _currency(reports.get('liability_total'))),
            kpi_card('Total Ekuitas', _currency(reports.get('total_equity'))),
        ]
        table = Table(
            [cards[:3], cards[3:]],
            colWidths=[page_width / 3] * 3,
        )
        table.setStyle(TableStyle([
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor(BORDER)),
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(PALE)),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ]))
        return table

    def trial_balance_table():
        data = [[
            Paragraph('KODE', table_header_center),
            Paragraph('NAMA AKUN', table_header_left),
            Paragraph('DEBIT (Rp)', table_header_right),
            Paragraph('KREDIT (Rp)', table_header_right),
            Paragraph('SALDO (Rp)', table_header_right),
            Paragraph('D/K', table_header_center),
        ]]
        has_entries = bool(reports.get('trial_balance'))
        for item in reports.get('trial_balance', []):
            data.append([
                Paragraph(escape(str(item.get('account_code', ''))), cell_center),
                Paragraph(escape(str(item.get('account_name', ''))), cell_style),
                Paragraph(_currency(item.get('trial_debit')) if item.get('trial_debit') else '-', cell_right),
                Paragraph(_currency(item.get('trial_credit')) if item.get('trial_credit') else '-', cell_right),
                Paragraph(_currency(item.get('balance')), cell_right),
                Paragraph('D' if item.get('normal_balance') == 'debit' else 'K', cell_center),
            ])
        if not has_entries:
            data.append([
                Paragraph('Tidak ada saldo akun pada periode ini.', cell_muted), '', '', '', '', '',
            ])
        data.append([
            Paragraph('TOTAL', total_left), '',
            Paragraph(_currency(reports.get('trial_debit')), total_right),
            Paragraph(_currency(reports.get('trial_credit')), total_right),
            Paragraph('-', total_right),
            '',
        ])
        table = Table(
            data,
            colWidths=[page_width * 0.08, page_width * 0.42,
                       page_width * 0.15, page_width * 0.15,
                       page_width * 0.14, page_width * 0.06],
            repeatRows=1,
        )
        style_commands = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(NAVY)),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.white, colors.HexColor(PALE)]),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor(BORDER)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('SPAN', (0, -1), (1, -1)),
            ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor(SOFT_TEAL)),
            ('LINEABOVE', (0, -1), (-1, -1), 0.8, colors.HexColor(TEAL)),
        ]
        if not has_entries:
            style_commands.append(('SPAN', (0, 1), (-1, 1)))
        table.setStyle(TableStyle(style_commands))
        return table

    def two_column_table(rows, highlight_last=True):
        data = [[Paragraph('KOMPONEN', table_header_left), Paragraph('JUMLAH (Rp)', table_header_right)]]
        for label, value in rows:
            data.append([Paragraph(escape(label), cell_style), Paragraph(_currency(value), cell_right)])
        style_commands = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(NAVY)),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2 if highlight_last else -1), [colors.white, colors.HexColor(PALE)]),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor(BORDER)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 7),
            ('RIGHTPADDING', (0, 0), (-1, -1), 7),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]
        if highlight_last:
            style_commands.extend([
                ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor(SOFT_TEAL)),
                ('LINEABOVE', (0, -1), (-1, -1), 0.8, colors.HexColor(TEAL)),
            ])
        table = Table(
            data,
            colWidths=[page_width * 0.72, page_width * 0.28],
            repeatRows=1,
        )
        table.setStyle(TableStyle(style_commands))
        return table

    def income_statement_table():
        data = [[Paragraph('KOMPONEN', table_header_left), Paragraph('JUMLAH (Rp)', table_header_right)]]
        style_commands = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(NAVY)),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor(BORDER)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 7),
            ('RIGHTPADDING', (0, 0), (-1, -1), 7),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]

        def group_row(label):
            row_index = len(data)
            data.append([Paragraph(escape(label), group_style), ''])
            style_commands.extend([
                ('SPAN', (0, row_index), (-1, row_index)),
                ('BACKGROUND', (0, row_index), (-1, row_index), colors.HexColor(SOFT_TEAL)),
            ])

        def detail_row(item):
            data.append([
                Paragraph(escape(f"{item.get('account_code', '')}  {item.get('account_name', '')}"), cell_indent),
                Paragraph(_currency(item.get('balance')), cell_right),
            ])

        def total_row(label, value):
            data.append([Paragraph(escape(label), total_left), Paragraph(_currency(value), total_right)])

        def blank_row(label):
            data.append([Paragraph(escape(label), cell_muted), ''])

        group_row('PENDAPATAN')
        if reports.get('income_details'):
            for item in reports['income_details']:
                detail_row(item)
        else:
            blank_row('Tidak ada akun pendapatan pada periode ini.')
        total_row('Total Pendapatan', reports.get('income'))

        group_row('BEBAN DAN HPP')
        if reports.get('expense_details'):
            for item in reports['expense_details']:
                detail_row(item)
        else:
            blank_row('Tidak ada akun beban pada periode ini.')
        total_row('Total Beban dan HPP', reports.get('expenses'))

        profit_index = len(data)
        data.append([
            Paragraph('LABA / (RUGI) BERSIH', total_white_left),
            Paragraph(_currency(reports.get('profit')), total_white_right),
        ])
        style_commands.extend([
            ('BACKGROUND', (0, profit_index), (-1, profit_index), colors.HexColor(TEAL)),
            ('TOPPADDING', (0, profit_index), (-1, profit_index), 6),
            ('BOTTOMPADDING', (0, profit_index), (-1, profit_index), 6),
        ])
        table = Table(
            data,
            colWidths=[page_width * 0.72, page_width * 0.28],
            repeatRows=1,
        )
        table.setStyle(TableStyle(style_commands))
        return table

    def ratios_table():
        data = [[
            Paragraph('ANALISIS', table_header_left),
            Paragraph('HASIL', table_header_right),
            Paragraph('SATUAN', table_header_center),
        ]]
        for label, value, unit in reports.get('ratios', []):
            data.append([
                Paragraph(escape(label), cell_style),
                Paragraph(escape(_ratio_value(value)) if value is not None else 'Belum dapat dihitung', cell_right),
                Paragraph(escape(unit if value is not None else '-'), cell_center),
            ])
        table = Table(
            data,
            colWidths=[page_width * 0.54, page_width * 0.31, page_width * 0.15],
            repeatRows=1,
        )
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(NAVY)),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor(PALE)]),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor(BORDER)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('RIGHTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        return table

    def side_statement(title, entries, total_label, total_value, empty_label, width=None):
        table_width = width or (page_width / 2 - 2 * mm)
        data = [[Paragraph(escape(title), group_style), '']]
        style_commands = [
            ('SPAN', (0, 0), (-1, 0)),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(SOFT_TEAL)),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor(BORDER)),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]
        data.append([Paragraph('Akun', table_header_left), Paragraph('Jumlah (Rp)', table_header_right)])
        style_commands.append(('BACKGROUND', (0, 1), (-1, 1), colors.HexColor(NAVY)))
        if entries:
            for entry in entries:
                if entry.get('type') == 'group':
                    row_index = len(data)
                    data.append([Paragraph(escape(entry['label']), group_style), ''])
                    style_commands.extend([
                        ('SPAN', (0, row_index), (-1, row_index)),
                        ('BACKGROUND', (0, row_index), (-1, row_index), colors.HexColor(PALE)),
                    ])
                elif entry.get('type') == 'subtotal':
                    row_index = len(data)
                    data.append([
                        Paragraph(escape(entry['label']), total_left),
                        Paragraph(_currency(entry['value']), total_right),
                    ])
                    style_commands.append((
                        'BACKGROUND', (0, row_index), (-1, row_index),
                        colors.HexColor(SOFT_TEAL),
                    ))
                else:
                    data.append([
                        Paragraph(escape(entry['label']), cell_style),
                        Paragraph(_currency(entry['value']), cell_right),
                    ])
        else:
            row_index = len(data)
            data.append([Paragraph(escape(empty_label), cell_muted), ''])
            style_commands.append(('SPAN', (0, row_index), (-1, row_index)))
        total_index = len(data)
        data.append([Paragraph(escape(total_label), total_left), Paragraph(_currency(total_value), total_right)])
        style_commands.extend([
            ('BACKGROUND', (0, total_index), (-1, total_index), colors.HexColor(SOFT_TEAL)),
            ('LINEABOVE', (0, total_index), (-1, total_index), 0.8, colors.HexColor(TEAL)),
        ])
        table = Table(
            data,
            colWidths=[table_width - 38 * mm, 38 * mm],
            repeatRows=2,
        )
        table.setStyle(TableStyle(style_commands))
        return table

    elements = [identity_block(), Spacer(1, 6 * mm)]
    elements.append(section_bar('RINGKASAN KEUANGAN'))
    elements.append(Spacer(1, 2.5 * mm))
    elements.append(summary_table())
    elements.append(Spacer(1, 2 * mm))
    elements.append(Paragraph(
        f'Ringkasan pendapatan dan beban mencakup periode {escape(period_label)}. '
        f'Posisi aset, liabilitas, dan ekuitas disajikan per {escape(_date_label(end_date))}.',
        note_style,
    ))

    elements.append(Spacer(1, 7 * mm))
    elements.append(CondPageBreak(70 * mm))
    elements.append(section_bar('NERACA SALDO'))
    elements.append(Spacer(1, 2 * mm))
    elements.append(trial_balance_table())
    elements.append(Spacer(1, 1.5 * mm))
    elements.append(Paragraph(
        f'Saldo kumulatif sampai dengan {escape(_date_label(end_date))}. '
        'Kolom D/K menunjukkan saldo normal debit atau kredit.',
        note_style,
    ))

    elements.append(CondPageBreak(90 * mm))
    elements.append(Spacer(1, 8 * mm))
    elements.append(section_bar('LAPORAN LABA-RUGI'))
    elements.append(Spacer(1, 1 * mm))
    elements.append(Paragraph(f'Untuk periode {escape(period_label)}', note_style))
    elements.append(Spacer(1, 2 * mm))
    elements.append(income_statement_table())

    elements.append(CondPageBreak(65 * mm))
    elements.append(Spacer(1, 8 * mm))
    elements.append(section_bar('LAPORAN PERUBAHAN MODAL'))
    elements.append(Spacer(1, 1 * mm))
    elements.append(Paragraph(f'Untuk periode {escape(period_label)}', note_style))
    elements.append(Spacer(1, 2 * mm))
    equity_changes = reports.get('equity_changes', {})
    elements.append(two_column_table([
        ('Modal awal periode', equity_changes.get('beginning')),
        ('Laba / (Rugi) bersih periode ini', equity_changes.get('profit')),
        ('Perubahan modal lainnya (penambahan modal / prive)', equity_changes.get('other_changes')),
        ('Modal akhir periode', equity_changes.get('ending')),
    ]))

    elements.append(CondPageBreak(55 * mm))
    elements.append(Spacer(1, 8 * mm))
    elements.append(section_bar('LAPORAN ARUS KAS'))
    elements.append(Spacer(1, 1 * mm))
    elements.append(Paragraph(f'Untuk periode {escape(period_label)}', note_style))
    elements.append(Spacer(1, 2 * mm))
    cash_flow = reports.get('cash_flow', {})
    elements.append(two_column_table([
        ('Saldo kas awal periode', reports.get('cash_flow_opening_balance')),
        ('Arus kas dari aktivitas operasional', cash_flow.get('operasional')),
        ('Arus kas dari aktivitas investasi', cash_flow.get('investasi')),
        ('Arus kas dari aktivitas pendanaan', cash_flow.get('pendanaan')),
        ('Kenaikan / (Penurunan) kas bersih', reports.get('cash_flow_total')),
        ('Saldo kas akhir periode', reports.get('cash_flow_ending_balance')),
    ]))
    elements.append(Spacer(1, 1.5 * mm))
    elements.append(Paragraph(
        'Saldo kas awal mencakup saldo Neraca Awal dan saldo sebelum periode. Jurnal saldo awal dan transaksi nonkas tidak dihitung sebagai arus kas periode.',
        note_style,
    ))

    elements.append(CondPageBreak(45 * mm))
    elements.append(Spacer(1, 8 * mm))
    elements.append(section_bar('RASIO KEUANGAN'))
    elements.append(Spacer(1, 1 * mm))
    elements.append(Paragraph(f'Indikator untuk periode {escape(period_label)}', note_style))
    elements.append(Spacer(1, 2 * mm))
    elements.append(ratios_table())
    elements.append(Spacer(1, 1.5 * mm))
    elements.append(Paragraph(
        'Rasio merupakan indikator sederhana dan bukan pengganti analisis akuntan.',
        note_style,
    ))

    asset_entries = [
        {'type': 'item', 'label': f"{item.get('account_code', '')} - {item.get('account_name', '')}",
         'value': item.get('balance')}
        for item in reports.get('assets', [])
    ]
    right_entries = []
    for item in reports.get('liabilities', []):
        right_entries.append({
            'type': 'item',
            'label': f"{item.get('account_code', '')} - {item.get('account_name', '')}",
            'value': item.get('balance'),
        })
    if reports.get('liabilities'):
        right_entries.append({'type': 'subtotal', 'label': 'Total Liabilitas',
                              'value': reports.get('liability_total')})
    right_entries.append({'type': 'group', 'label': 'EKUITAS'})
    for item in reports.get('equity', []):
        right_entries.append({
            'type': 'item',
            'label': f"{item.get('account_code', '')} - {item.get('account_name', '')}",
            'value': item.get('balance'),
        })
    right_entries.extend([
        {'type': 'item', 'label': 'Laba ditahan sebelum periode',
         'value': reports.get('retained_earnings')},
        {'type': 'item', 'label': 'Laba / (Rugi) periode ini', 'value': reports.get('profit')},
        {'type': 'subtotal', 'label': 'Total Ekuitas', 'value': reports.get('total_equity')},
    ])
    max_balance_rows = max(len(asset_entries), len(right_entries))
    if max_balance_rows > 18:
        elements.append(PageBreak())
    else:
        elements.append(CondPageBreak(150 * mm))
    elements.append(Spacer(1, 6 * mm))
    elements.append(section_bar('LAPORAN POSISI KEUANGAN'))
    elements.append(Spacer(1, 1 * mm))
    elements.append(Paragraph(f'Per {escape(_date_label(end_date))}', note_style))
    elements.append(Spacer(1, 2 * mm))
    if max_balance_rows > 26:
        elements.append(side_statement(
            'ASET', asset_entries, 'Total Aset', reports.get('asset_total'),
            'Tidak ada akun aset.', width=page_width,
        ))
        elements.append(Spacer(1, 5 * mm))
        elements.append(side_statement(
            'LIABILITAS DAN EKUITAS', right_entries, 'Total Liabilitas dan Ekuitas',
            _decimal(reports.get('liability_total')) + _decimal(reports.get('total_equity')),
            'Tidak ada akun liabilitas atau ekuitas.', width=page_width,
        ))
    else:
        balance_outer = Table(
            [[
                side_statement('ASET', asset_entries, 'Total Aset', reports.get('asset_total'),
                               'Tidak ada akun aset.'),
                side_statement('LIABILITAS DAN EKUITAS', right_entries, 'Total Liabilitas dan Ekuitas',
                               _decimal(reports.get('liability_total')) + _decimal(reports.get('total_equity')),
                               'Tidak ada akun liabilitas atau ekuitas.'),
            ]],
            colWidths=[page_width / 2, page_width / 2],
        )
        balance_outer.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (0, 0), 0),
            ('RIGHTPADDING', (0, 0), (0, 0), 2 * mm),
            ('LEFTPADDING', (1, 0), (1, 0), 2 * mm),
            ('RIGHTPADDING', (1, 0), (1, 0), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ]))
        elements.append(balance_outer)
    elements.append(Spacer(1, 2 * mm))
    elements.append(Paragraph(
        f'Laporan posisi keuangan disusun per {escape(_date_label(end_date))}.',
        note_style,
    ))

    elements.append(Spacer(1, 10 * mm))
    elements.append(Paragraph(
        f'Laporan ini dihasilkan secara otomatis oleh SICATAT.IN pada {escape(generated_at)}.',
        note_style,
    ))
    elements.append(Spacer(1, 4 * mm))
    signature = Table(
        [
            [Paragraph('Dibuat oleh,', signature_style), Paragraph('Disetujui oleh,', signature_style)],
            ['', ''],
            [Paragraph(escape(prepared_by or 'SICATAT.IN'), signature_name_style),
             Paragraph(escape(business_name), signature_name_style)],
            [Paragraph('Tanggal: ' + escape(_date_label(now)), signature_style),
             Paragraph('Pemilik Usaha', signature_style)],
        ],
        colWidths=[page_width / 2, page_width / 2],
    )
    signature.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 1),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
        ('TOPPADDING', (0, 1), (-1, 1), 14),
        ('BOTTOMPADDING', (0, 1), (-1, 1), 8),
    ]))
    elements.append(signature)

    footer_context = {
        'business_name': business_name,
        'left_margin': doc.leftMargin,
        'right_margin': doc.rightMargin,
        'period_label': period_label,
    }

    class _ReportCanvas(canvas.Canvas):
        def __init__(self, *args, **kwargs):
            self._footer_context = kwargs.pop('footer_context', {})
            self._saved_page_states = []
            canvas.Canvas.__init__(self, *args, **kwargs)

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total_pages = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_footer(total_pages)
                canvas.Canvas.showPage(self)
            canvas.Canvas.save(self)

        def _draw_footer(self, total_pages):
            context = self._footer_context
            page_width_value = A4[0]
            left = context.get('left_margin', 14 * mm)
            right = page_width_value - context.get('right_margin', 14 * mm)
            footer_y = 10 * mm
            self.saveState()
            self.setStrokeColor(colors.HexColor(BORDER))
            self.setLineWidth(0.5)
            self.line(left, footer_y + 4 * mm, right, footer_y + 4 * mm)
            self.setFont('Helvetica', 6.8)
            self.setFillColor(colors.HexColor(SLATE))
            self.drawString(left, footer_y, f"{context.get('business_name', '')}  |  Laporan Keuangan")
            self.drawRightString(right, footer_y, f"Halaman {self._pageNumber} dari {total_pages}")
            self.restoreState()

    def draw_later_page_header(pdf_canvas, document):
        pdf_canvas.saveState()
        pdf_canvas.setFont('Helvetica-Bold', 7.5)
        pdf_canvas.setFillColor(colors.HexColor(NAVY))
        pdf_canvas.drawString(document.leftMargin, A4[1] - 11 * mm, business_name)
        pdf_canvas.setFont('Helvetica', 7)
        pdf_canvas.setFillColor(colors.HexColor(SLATE))
        pdf_canvas.drawRightString(
            A4[0] - document.rightMargin,
            A4[1] - 11 * mm,
            f"Laporan Keuangan  |  {period_label}",
        )
        pdf_canvas.setStrokeColor(colors.HexColor(BORDER))
        pdf_canvas.setLineWidth(0.5)
        pdf_canvas.line(
            document.leftMargin,
            A4[1] - 13 * mm,
            A4[0] - document.rightMargin,
            A4[1] - 13 * mm,
        )
        pdf_canvas.restoreState()

    doc.build(
        elements,
        onLaterPages=draw_later_page_header,
        canvasmaker=partial(_ReportCanvas, footer_context=footer_context),
    )
    buffer.seek(0)
    response = make_response(buffer.getvalue())
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = (
        f'attachment; filename="laporan_keuangan_{_safe_filename(str(start_date))}_'
        f'{_safe_filename(str(end_date))}.pdf"'
    )
    return response


# ---------------------------------------------------------------------------
# Excel export
# ---------------------------------------------------------------------------

def export_umkm_report_excel(owner_id, start_date, end_date, prepared_by=None):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    reports = get_financial_reports(owner_id, start_date, end_date)
    settings = get_store_settings(owner_id)
    business_name = (settings.get('nama_toko') or 'SICATAT.IN').strip() or 'SICATAT.IN'
    period_label = _period_label(start_date, end_date)
    now = datetime.now()
    generated_at = f"{_date_label(now)}, {now.strftime('%H:%M')}"

    thin_side = Side(style='thin', color='D7E0E7')
    thin_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    medium_side = Side(style='medium', color='0F766E')
    currency_format = '"Rp" #,##0;[Red]("Rp" #,##0)'
    ratio_format = '0.00'

    def fill_range(ws, min_row, max_row, min_col, max_col, fill_color):
        if not fill_color:
            return
        fill = PatternFill('solid', fgColor=fill_color)
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                ws.cell(row=row, column=col).fill = fill

    def border_range(ws, min_row, max_row, min_col, max_col, border=thin_border):
        if not border:
            return
        for row in range(min_row, max_row + 1):
            for col in range(min_col, max_col + 1):
                ws.cell(row=row, column=col).border = border

    def merge_cell(ws, min_row, min_col, max_row, max_col, value, font, fill_color,
                   alignment, border=thin_border):
        ws.merge_cells(
            start_row=min_row, start_column=min_col,
            end_row=max_row, end_column=max_col,
        )
        cell = ws.cell(row=min_row, column=min_col, value=value)
        cell.font = font
        if fill_color:
            cell.fill = PatternFill('solid', fgColor=fill_color)
        cell.alignment = alignment
        fill_range(ws, min_row, max_row, min_col, max_col, fill_color)
        border_range(ws, min_row, max_row, min_col, max_col, border)
        return cell

    def sheet_title(ws, report_title, last_col):
        contact = ' | '.join(
            part for part in [
                (settings.get('telepon') or '').strip(),
                (settings.get('email') or '').strip(),
            ] if part
        )
        address = (settings.get('alamat') or '').strip()
        identity = ' | '.join(part for part in [address, contact] if part)
        merge_cell(
            ws, 1, 1, 1, last_col, business_name,
            Font(name='Calibri', size=15, bold=True, color='17324D'),
            None, Alignment(horizontal='left', vertical='center', indent=1),
        )
        merge_cell(
            ws, 2, 1, 2, last_col, identity or 'Pembukuan UMKM',
            Font(name='Calibri', size=9, color='64748B'),
            None, Alignment(horizontal='left', vertical='center', indent=1),
        )
        merge_cell(
            ws, 3, 1, 3, last_col, report_title.upper(),
            Font(name='Calibri', size=11, bold=True, color='FFFFFF'),
            '17324D', Alignment(horizontal='left', vertical='center', indent=1),
        )
        merge_cell(
            ws, 4, 1, 4, last_col,
            f'Periode: {period_label}    |    Dicetak: {generated_at}',
            Font(name='Calibri', size=9, color='64748B'),
            None, Alignment(horizontal='left', vertical='center', indent=1),
        )
        ws.row_dimensions[1].height = 26
        ws.row_dimensions[2].height = 16
        ws.row_dimensions[3].height = 25
        ws.row_dimensions[4].height = 18
        ws.row_dimensions[5].height = 7
        for col in range(1, last_col + 1):
            ws.cell(row=4, column=col).border = Border(bottom=Side(style='thin', color='0F766E'))

    def column_header(ws, row, headers, aligns):
        for index, (header, align) in enumerate(zip(headers, aligns), start=1):
            cell = ws.cell(row=row, column=index, value=header)
            cell.font = Font(name='Calibri', size=10, bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='0F766E')
            cell.alignment = Alignment(horizontal=align, vertical='center', wrap_text=True)
            cell.border = thin_border
        ws.row_dimensions[row].height = 26

    def data_row(ws, row, values, aligns, formats=None, fill_color=None,
                 bold=False, font_color='334155', italic=False, height=20):
        for index, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=index, value=value)
            cell.font = Font(
                name='Calibri', size=10, bold=bold, italic=italic, color=font_color,
            )
            if fill_color:
                cell.fill = PatternFill('solid', fgColor=fill_color)
            cell.border = thin_border
            cell.alignment = Alignment(
                horizontal=aligns[index - 1], vertical='center', wrap_text=True,
            )
            if formats and formats[index - 1]:
                cell.number_format = formats[index - 1]
        ws.row_dimensions[row].height = height

    def group_band(ws, row, last_col, label, fill_color='E6F4F1',
                   font_color='17324D', size=10):
        merge_cell(
            ws, row, 1, row, last_col, label,
            Font(name='Calibri', size=size, bold=True, color=font_color),
            fill_color, Alignment(horizontal='left', vertical='center', indent=1),
        )
        ws.row_dimensions[row].height = 20

    def note_row(ws, row, last_col, text, height=18):
        merge_cell(
            ws, row, 1, row, last_col, text,
            Font(name='Calibri', size=9, italic=True, color='64748B'),
            None, Alignment(horizontal='left', vertical='top', wrap_text=True),
            border=None,
        )
        ws.row_dimensions[row].height = height

    def setup_print(ws, last_row, last_col, title_rows, landscape=False):
        ws.sheet_view.showGridLines = False
        ws.sheet_view.zoomScale = 100
        ws.print_area = f'A1:{get_column_letter(last_col)}{max(last_row, 6)}'
        ws.print_title_rows = title_rows
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.orientation = 'landscape' if landscape else 'portrait'
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_options.horizontalCentered = True
        ws.page_margins.left = 0.5
        ws.page_margins.right = 0.5
        ws.page_margins.top = 0.6
        ws.page_margins.bottom = 0.6
        ws.page_margins.header = 0.25
        ws.page_margins.footer = 0.25
        ws.oddFooter.left.text = business_name
        ws.oddFooter.left.size = 8
        ws.oddFooter.left.color = '64748B'
        ws.oddFooter.center.text = '&A'
        ws.oddFooter.center.size = 8
        ws.oddFooter.center.color = '64748B'
        ws.oddFooter.right.text = 'Halaman &P dari &N'
        ws.oddFooter.right.size = 8
        ws.oddFooter.right.color = '64748B'

    def set_widths(ws, widths):
        for column, width in widths.items():
            ws.column_dimensions[column].width = width

    wb = Workbook()
    wb.properties.title = f'Laporan Keuangan {business_name}'
    wb.properties.subject = f'Periode {period_label}'
    wb.properties.creator = 'SICATAT.IN'
    wb.properties.description = 'Laporan keuangan UMKM yang disusun otomatis oleh SICATAT.IN.'

    # ------------------------------------------------------------------
    # Ringkasan
    # ------------------------------------------------------------------
    ws = wb.active
    ws.title = 'Ringkasan'
    ws.sheet_properties.tabColor = '17324D'
    last_col = 6
    sheet_title(ws, 'Ringkasan Laporan Keuangan', last_col)
    kpis = [
        ('Pendapatan', reports.get('income'), currency_format),
        ('Beban dan HPP', reports.get('expenses'), currency_format),
        ('Laba / (Rugi) Bersih', reports.get('profit'), currency_format),
        ('Total Aset', reports.get('asset_total'), currency_format),
        ('Total Liabilitas', reports.get('liability_total'), currency_format),
        ('Total Ekuitas', reports.get('total_equity'), currency_format),
    ]
    card_positions = [
        (6, 7, 1, 2), (6, 7, 3, 4), (6, 7, 5, 6),
        (9, 10, 1, 2), (9, 10, 3, 4), (9, 10, 5, 6),
    ]
    for (label, value, number_format), (label_row, value_row, start_col, end_col) in zip(kpis, card_positions):
        merge_cell(
            ws, label_row, start_col, label_row, end_col, label.upper(),
            Font(name='Calibri', size=9, bold=True, color='64748B'),
            'F3F6F8', Alignment(horizontal='center', vertical='center'),
        )
        value_cell = merge_cell(
            ws, value_row, start_col, value_row, end_col, float(_decimal(value)),
            Font(name='Calibri', size=14, bold=True, color='0F766E'),
            'E6F4F1', Alignment(horizontal='center', vertical='center'),
        )
        value_cell.number_format = number_format
    for row in (6, 9):
        ws.row_dimensions[row].height = 24
    for row in (7, 10):
        ws.row_dimensions[row].height = 32
    ws.row_dimensions[8].height = 7

    group_band(ws, 12, last_col, 'DAFTAR LAPORAN', fill_color='17324D', font_color='FFFFFF', size=10)
    header_cells = [
        (1, 1, 'No.', 'center'),
        (2, 2, 'Laporan', 'left'),
        (3, 5, 'Isi Laporan', 'left'),
        (6, 6, 'Lembar Kerja', 'center'),
    ]
    for start_col, end_col, header, align in header_cells:
        if start_col != end_col:
            ws.merge_cells(start_row=13, start_column=start_col, end_row=13, end_column=end_col)
        fill_range(ws, 13, 13, start_col, end_col, '0F766E')
        border_range(ws, 13, 13, start_col, end_col, thin_border)
        cell = ws.cell(row=13, column=start_col, value=header)
        cell.font = Font(name='Calibri', size=10, bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='0F766E')
        cell.alignment = Alignment(horizontal=align, vertical='center', wrap_text=True)
    ws.row_dimensions[13].height = 25

    report_index = [
        ('Neraca Saldo', 'Saldo debit, kredit, dan saldo setiap akun sampai akhir periode.', 'Neraca Saldo'),
        ('Laba Rugi', 'Pendapatan, beban dan HPP, serta laba atau rugi periode berjalan.', 'Laba Rugi'),
        ('Perubahan Modal', 'Modal awal, laba atau rugi, perubahan modal lain, dan modal akhir.', 'Perubahan Modal'),
        ('Arus Kas', 'Arus kas operasional, investasi, pendanaan, dan perubahan kas bersih.', 'Arus Kas'),
        ('Rasio Keuangan', 'Rasio lancar, utang terhadap aset, perputaran persediaan, dan aset.', 'Rasio Keuangan'),
        ('Posisi Keuangan', 'Posisi aset, liabilitas, dan ekuitas pada akhir periode.', 'Posisi Keuangan'),
    ]
    start_row = 14
    for offset, (name, description, sheet_name) in enumerate(report_index):
        row = start_row + offset
        row_fill = 'FFFFFF' if offset % 2 == 0 else 'F3F6F8'
        data_row(
            ws, row, [offset + 1, name, description, None, None, 'Buka'],
            ['center', 'left', 'left', 'left', 'left', 'center'],
            formats=[None, None, None, None, None, None],
            fill_color=row_fill,
        )
        ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=5)
        fill_range(ws, row, row, 3, 5, row_fill)
        border_range(ws, row, row, 3, 5, thin_border)
        link_cell = ws.cell(row=row, column=6)
        link_cell.hyperlink = f"#'{sheet_name}'!A1"
        link_cell.font = Font(name='Calibri', size=10, bold=True, color='0F766E', underline='single')
        ws.row_dimensions[row].height = 24

    note_row(ws, start_row + len(report_index) + 1, last_col,
             'Laporan disusun otomatis dari jurnal pembukuan UMKM. Gunakan lembar kerja terpisah untuk '
             'melihat rincian setiap laporan. Angka dalam Rupiah dan telah dibulatkan ke satuan terdekat.'
             + (f' Disusun oleh: {prepared_by}.' if prepared_by else ''),
             height=32)
    set_widths(ws, {'A': 6, 'B': 26, 'C': 28, 'D': 18, 'E': 18, 'F': 18})
    setup_print(ws, start_row + len(report_index) + 1, last_col, '1:4')

    # ------------------------------------------------------------------
    # Neraca Saldo
    # ------------------------------------------------------------------
    ws = wb.create_sheet('Neraca Saldo')
    ws.sheet_properties.tabColor = '0F766E'
    last_col = 6
    sheet_title(ws, 'Neraca Saldo', last_col)
    column_header(ws, 6, ['Kode', 'Nama Akun', 'Debit (Rp)', 'Kredit (Rp)', 'Saldo (Rp)', 'D/K'],
                  ['center', 'left', 'right', 'right', 'right', 'center'])
    row = 7
    trial_balance = reports.get('trial_balance', [])
    if trial_balance:
        for offset, item in enumerate(trial_balance):
            data_row(
                ws, row,
                [
                    str(item.get('account_code', '')),
                    str(item.get('account_name', '')),
                    float(_decimal(item.get('trial_debit'))) if item.get('trial_debit') else None,
                    float(_decimal(item.get('trial_credit'))) if item.get('trial_credit') else None,
                    float(_decimal(item.get('balance'))),
                    'D' if item.get('normal_balance') == 'debit' else 'K',
                ],
                ['center', 'left', 'right', 'right', 'right', 'center'],
                formats=[None, None, currency_format, currency_format, currency_format, None],
                fill_color='FFFFFF' if offset % 2 == 0 else 'F3F6F8',
            )
            row += 1
    else:
        merge_cell(
            ws, row, 1, row, last_col, 'Tidak ada saldo akun pada periode ini.',
            Font(name='Calibri', size=10, italic=True, color='64748B'),
            'FFFFFF', Alignment(horizontal='center', vertical='center'), thin_border,
        )
        row += 1
    merge_cell(
        ws, row, 1, row, 2, 'TOTAL',
        Font(name='Calibri', size=10, bold=True, color='17324D'),
        'E6F4F1', Alignment(horizontal='left', vertical='center', indent=1),
    )
    total_values = [None, None, float(_decimal(reports.get('trial_debit'))),
                    float(_decimal(reports.get('trial_credit'))), None, None]
    for col in range(1, last_col + 1):
        value = total_values[col - 1] if col > 2 else None
        if col == 1:
            continue
        cell = ws.cell(row=row, column=col, value=value)
        cell.font = Font(name='Calibri', size=10, bold=True, color='17324D')
        cell.fill = PatternFill('solid', fgColor='E6F4F1')
        cell.alignment = Alignment(horizontal='right', vertical='center')
        cell.border = Border(
            left=thin_side, right=thin_side,
            top=Side(style='medium', color='0F766E'), bottom=thin_side,
        )
        if col in (3, 4, 5):
            cell.number_format = currency_format
    ws.cell(row=row, column=1).border = Border(
        left=thin_side, top=Side(style='medium', color='0F766E'), bottom=thin_side,
    )
    ws.cell(row=row, column=2).border = Border(
        top=Side(style='medium', color='0F766E'), bottom=thin_side, right=thin_side,
    )
    ws.row_dimensions[row].height = 24
    note_row(ws, row + 2, last_col,
             f'Saldo kumulatif sampai dengan {_date_label(end_date)}. Kolom D/K menunjukkan saldo normal debit atau kredit.')
    set_widths(ws, {'A': 12, 'B': 44, 'C': 17, 'D': 17, 'E': 17, 'F': 7})
    ws.freeze_panes = 'A7'
    setup_print(ws, row + 2, last_col, '1:6')

    # ------------------------------------------------------------------
    # Laba Rugi
    # ------------------------------------------------------------------
    ws = wb.create_sheet('Laba Rugi')
    ws.sheet_properties.tabColor = '0F766E'
    last_col = 2
    sheet_title(ws, 'Laporan Laba-Rugi', last_col)
    column_header(ws, 6, ['Komponen', 'Jumlah (Rp)'], ['left', 'right'])
    row = 7

    def write_group_and_details(group_title, details, total_label, total_value, empty_text):
        nonlocal row
        group_band(ws, row, last_col, group_title)
        row += 1
        if details:
            for offset, item in enumerate(details):
                data_row(
                    ws, row,
                    [f"{item.get('account_code', '')}  {item.get('account_name', '')}",
                     float(_decimal(item.get('balance')))],
                    ['left', 'right'],
                    formats=[None, currency_format],
                    fill_color='FFFFFF' if offset % 2 == 0 else 'F3F6F8',
                )
                ws.cell(row=row, column=1).alignment = Alignment(
                    horizontal='left', vertical='center', indent=1, wrap_text=True,
                )
                row += 1
        else:
            merge_cell(
                ws, row, 1, row, last_col, empty_text,
                Font(name='Calibri', size=10, italic=True, color='64748B'),
                'FFFFFF', Alignment(horizontal='left', vertical='center', indent=1),
            )
            row += 1
        data_row(
            ws, row, [total_label, float(_decimal(total_value))],
            ['left', 'right'], formats=[None, currency_format],
            fill_color='E6F4F1', bold=True, font_color='17324D', height=23,
        )
        for col in range(1, last_col + 1):
            ws.cell(row=row, column=col).border = Border(
                left=thin_side, right=thin_side,
                top=Side(style='medium', color='0F766E'), bottom=thin_side,
            )
        row += 1

    write_group_and_details(
        'PENDAPATAN', reports.get('income_details'), 'Total Pendapatan',
        reports.get('income'), 'Tidak ada akun pendapatan pada periode ini.',
    )
    write_group_and_details(
        'BEBAN DAN HPP', reports.get('expense_details'), 'Total Beban dan HPP',
        reports.get('expenses'), 'Tidak ada akun beban pada periode ini.',
    )
    profit_row = row
    data_row(
        ws, profit_row, ['LABA / (RUGI) BERSIH', float(_decimal(reports.get('profit')))],
        ['left', 'right'], formats=[None, currency_format],
        fill_color='0F766E', bold=True, font_color='FFFFFF', height=26,
    )
    row += 1
    note_row(ws, row + 1, last_col,
             f'Laporan laba-rugi untuk periode {period_label}.')
    set_widths(ws, {'A': 60, 'B': 24})
    ws.freeze_panes = 'A7'
    setup_print(ws, row + 1, last_col, '1:6')

    # ------------------------------------------------------------------
    # Perubahan Modal
    # ------------------------------------------------------------------
    ws = wb.create_sheet('Perubahan Modal')
    ws.sheet_properties.tabColor = '0F766E'
    last_col = 2
    sheet_title(ws, 'Laporan Perubahan Modal', last_col)
    column_header(ws, 6, ['Komponen', 'Jumlah (Rp)'], ['left', 'right'])
    equity_changes = reports.get('equity_changes', {})
    equity_rows = [
        ('Modal awal periode', equity_changes.get('beginning')),
        ('Laba / (Rugi) bersih periode ini', equity_changes.get('profit')),
        ('Perubahan modal lainnya (penambahan modal / prive)', equity_changes.get('other_changes')),
    ]
    row = 7
    for offset, (label, value) in enumerate(equity_rows):
        data_row(
            ws, row, [label, float(_decimal(value))], ['left', 'right'],
            formats=[None, currency_format],
            fill_color='FFFFFF' if offset % 2 == 0 else 'F3F6F8',
        )
        row += 1
    data_row(
        ws, row, ['Modal akhir periode', float(_decimal(equity_changes.get('ending')))],
        ['left', 'right'], formats=[None, currency_format],
        fill_color='E6F4F1', bold=True, font_color='17324D', height=24,
    )
    for col in range(1, last_col + 1):
        ws.cell(row=row, column=col).border = Border(
            left=thin_side, right=thin_side,
            top=Side(style='medium', color='0F766E'), bottom=thin_side,
        )
    row += 1
    note_row(ws, row + 1, last_col, f'Perubahan modal untuk periode {period_label}.')
    set_widths(ws, {'A': 60, 'B': 24})
    ws.freeze_panes = 'A7'
    setup_print(ws, row + 1, last_col, '1:6')

    # ------------------------------------------------------------------
    # Arus Kas
    # ------------------------------------------------------------------
    ws = wb.create_sheet('Arus Kas')
    ws.sheet_properties.tabColor = '0F766E'
    last_col = 2
    sheet_title(ws, 'Laporan Arus Kas', last_col)
    column_header(ws, 6, ['Komponen', 'Jumlah (Rp)'], ['left', 'right'])
    cash_flow = reports.get('cash_flow', {})
    cash_rows = [
        ('Saldo kas awal periode', reports.get('cash_flow_opening_balance')),
        ('Arus kas dari aktivitas operasional', cash_flow.get('operasional')),
        ('Arus kas dari aktivitas investasi', cash_flow.get('investasi')),
        ('Arus kas dari aktivitas pendanaan', cash_flow.get('pendanaan')),
        ('Kenaikan / (Penurunan) kas bersih', reports.get('cash_flow_total')),
        ('Saldo kas akhir periode', reports.get('cash_flow_ending_balance')),
    ]
    row = 7
    for offset, (label, value) in enumerate(cash_rows):
        data_row(
            ws, row, [label, float(_decimal(value))], ['left', 'right'],
            formats=[None, currency_format],
            fill_color='FFFFFF' if offset % 2 == 0 else 'F3F6F8',
            bold=offset >= 4,
        )
        row += 1
    for total_row in (row - 2, row - 1):
        for col in range(1, last_col + 1):
            ws.cell(row=total_row, column=col).fill = PatternFill(
                'solid', fgColor='E6F4F1'
            )
            ws.cell(row=total_row, column=col).font = Font(
                name='Calibri', size=10, bold=True, color='17324D'
            )
            ws.cell(row=total_row, column=col).border = Border(
                left=thin_side, right=thin_side,
                top=Side(style='medium', color='0F766E'), bottom=thin_side,
            )
    note_row(ws, row + 1, last_col,
             'Saldo kas awal mencakup saldo Neraca Awal dan saldo sebelum periode. Jurnal saldo awal dan transaksi nonkas tidak dihitung sebagai arus kas periode.')
    set_widths(ws, {'A': 60, 'B': 24})
    ws.freeze_panes = 'A7'
    setup_print(ws, row + 1, last_col, '1:6')

    # ------------------------------------------------------------------
    # Rasio Keuangan
    # ------------------------------------------------------------------
    ws = wb.create_sheet('Rasio Keuangan')
    ws.sheet_properties.tabColor = '0F766E'
    last_col = 3
    sheet_title(ws, 'Rasio Keuangan', last_col)
    column_header(ws, 6, ['Analisis', 'Hasil', 'Satuan'], ['left', 'right', 'center'])
    row = 7
    for offset, (label, value, unit) in enumerate(reports.get('ratios', [])):
        if value is None:
            values = [label, 'Belum dapat dihitung', '-']
            formats = [None, None, None]
        else:
            values = [label, float(_decimal(value)), unit]
            formats = [None, ratio_format, None]
        data_row(
            ws, row, values, ['left', 'right', 'center'], formats=formats,
            fill_color='FFFFFF' if offset % 2 == 0 else 'F3F6F8',
        )
        row += 1
    note_row(ws, row + 1, last_col,
             'Rasio merupakan indikator sederhana dan bukan pengganti analisis akuntan.')
    set_widths(ws, {'A': 54, 'B': 20, 'C': 16})
    ws.freeze_panes = 'A7'
    setup_print(ws, row + 1, last_col, '1:6')

    # ------------------------------------------------------------------
    # Posisi Keuangan
    # ------------------------------------------------------------------
    ws = wb.create_sheet('Posisi Keuangan')
    ws.sheet_properties.tabColor = '17324D'
    last_col = 5
    sheet_title(ws, 'Laporan Posisi Keuangan', last_col)
    merge_cell(
        ws, 6, 1, 6, 2, 'ASET',
        Font(name='Calibri', size=10, bold=True, color='17324D'),
        'E6F4F1', Alignment(horizontal='left', vertical='center', indent=1),
    )
    merge_cell(
        ws, 6, 4, 6, 5, 'LIABILITAS DAN EKUITAS',
        Font(name='Calibri', size=10, bold=True, color='17324D'),
        'E6F4F1', Alignment(horizontal='left', vertical='center', indent=1),
    )
    column_header(ws, 7, ['Akun', 'Jumlah (Rp)', '', 'Akun', 'Jumlah (Rp)'],
                  ['left', 'right', 'center', 'left', 'right'])
    ws.cell(row=7, column=3).fill = PatternFill(fill_type=None)
    ws.cell(row=7, column=3).border = Border()

    left_entries = [
        {'type': 'item', 'label': f"{item.get('account_code', '')} - {item.get('account_name', '')}",
         'value': item.get('balance')}
        for item in reports.get('assets', [])
    ]
    right_entries = []
    for item in reports.get('liabilities', []):
        right_entries.append({
            'type': 'item',
            'label': f"{item.get('account_code', '')} - {item.get('account_name', '')}",
            'value': item.get('balance'),
        })
    if reports.get('liabilities'):
        right_entries.append({'type': 'subtotal', 'label': 'Total Liabilitas',
                              'value': reports.get('liability_total')})
    right_entries.append({'type': 'group', 'label': 'EKUITAS'})
    for item in reports.get('equity', []):
        right_entries.append({
            'type': 'item',
            'label': f"{item.get('account_code', '')} - {item.get('account_name', '')}",
            'value': item.get('balance'),
        })
    right_entries.extend([
        {'type': 'item', 'label': 'Laba ditahan sebelum periode',
         'value': reports.get('retained_earnings')},
        {'type': 'item', 'label': 'Laba / (Rugi) periode ini', 'value': reports.get('profit')},
        {'type': 'subtotal', 'label': 'Total Ekuitas', 'value': reports.get('total_equity')},
    ])

    start_row = 8
    left_rows_used = max(len(left_entries), 1)
    right_rows_used = max(len(right_entries), 1)
    last_entry_row = start_row + max(left_rows_used, right_rows_used) - 1

    def write_side(entries, start_col, empty_label):
        current_row = start_row
        if entries:
            for offset, entry in enumerate(entries):
                entry_type = entry.get('type')
                if entry_type == 'group':
                    merge_cell(
                        ws, current_row, start_col, current_row, start_col + 1, entry['label'],
                        Font(name='Calibri', size=10, bold=True, color='17324D'),
                        'F3F6F8', Alignment(horizontal='left', vertical='center', indent=1),
                    )
                    ws.row_dimensions[current_row].height = 21
                    current_row += 1
                    continue
                is_subtotal = entry_type == 'subtotal'
                row_fill = 'E6F4F1' if is_subtotal else (
                    'FFFFFF' if offset % 2 == 0 else 'F3F6F8'
                )
                label_cell = ws.cell(row=current_row, column=start_col, value=entry['label'])
                label_cell.font = Font(
                    name='Calibri', size=10, bold=is_subtotal,
                    color='17324D' if is_subtotal else '334155',
                )
                label_cell.alignment = Alignment(
                    horizontal='left', vertical='center', wrap_text=True, indent=1,
                )
                label_cell.border = thin_border
                label_cell.fill = PatternFill('solid', fgColor=row_fill)
                value_cell = ws.cell(
                    row=current_row, column=start_col + 1,
                    value=float(_decimal(entry.get('value'))),
                )
                value_cell.font = Font(
                    name='Calibri', size=10, bold=is_subtotal,
                    color='17324D' if is_subtotal else '334155',
                )
                value_cell.alignment = Alignment(horizontal='right', vertical='center')
                value_cell.border = thin_border
                value_cell.number_format = currency_format
                value_cell.fill = PatternFill('solid', fgColor=row_fill)
                ws.row_dimensions[current_row].height = 24
                current_row += 1
        else:
            merge_cell(
                ws, current_row, start_col, current_row, start_col + 1, empty_label,
                Font(name='Calibri', size=10, italic=True, color='64748B'),
                'FFFFFF', Alignment(horizontal='center', vertical='center'),
            )
            ws.row_dimensions[current_row].height = 24
            current_row += 1
        while current_row <= last_entry_row:
            pad_fill = 'FFFFFF' if (current_row - start_row) % 2 == 0 else 'F3F6F8'
            for col in (start_col, start_col + 1):
                cell = ws.cell(row=current_row, column=col)
                cell.fill = PatternFill('solid', fgColor=pad_fill)
                cell.border = thin_border
            ws.row_dimensions[current_row].height = 24
            current_row += 1

    write_side(left_entries, 1, 'Tidak ada akun aset.')
    write_side(right_entries, 4, 'Tidak ada akun liabilitas atau ekuitas.')

    total_row = last_entry_row + 1
    for start_col, label, value in (
        (1, 'Total Aset', reports.get('asset_total')),
        (4, 'Total Liabilitas dan Ekuitas',
         _decimal(reports.get('liability_total')) + _decimal(reports.get('total_equity'))),
    ):
        label_cell = ws.cell(row=total_row, column=start_col, value=label)
        label_cell.font = Font(name='Calibri', size=10, bold=True, color='FFFFFF')
        label_cell.fill = PatternFill('solid', fgColor='0F766E')
        label_cell.alignment = Alignment(horizontal='left', vertical='center', indent=1)
        label_cell.border = Border(left=thin_side, right=thin_side,
                                   top=medium_side, bottom=medium_side)
        value_cell = ws.cell(row=total_row, column=start_col + 1, value=float(_decimal(value)))
        value_cell.font = Font(name='Calibri', size=10, bold=True, color='FFFFFF')
        value_cell.fill = PatternFill('solid', fgColor='0F766E')
        value_cell.alignment = Alignment(horizontal='right', vertical='center')
        value_cell.number_format = currency_format
        value_cell.border = Border(left=thin_side, right=thin_side,
                                   top=medium_side, bottom=medium_side)
    ws.row_dimensions[total_row].height = 24

    note_row(ws, total_row + 2, last_col,
             f'Laporan posisi keuangan disusun per {_date_label(end_date)}.')
    set_widths(ws, {'A': 32, 'B': 18, 'C': 3, 'D': 32, 'E': 18})
    ws.freeze_panes = 'A8'
    setup_print(ws, total_row + 2, last_col, '1:7')

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    response = make_response(output.getvalue())
    response.headers['Content-Type'] = (
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response.headers['Content-Disposition'] = (
        f'attachment; filename="laporan_keuangan_{_safe_filename(str(start_date))}_'
        f'{_safe_filename(str(end_date))}.xlsx"'
    )
    return response
