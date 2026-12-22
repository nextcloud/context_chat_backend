#
# SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
'''Tests for the ODS document loader.

Google Drive exports ODS sheets with cells like "-08:00" typed as
office:value-type="time". The pandas ODF reader casts those through
pd.Timestamp and aborts the whole document; the dedicated ODS loader
extracts the rendered cell text instead, so a single unparseable cell
cannot fail indexing.
'''

from io import BytesIO

from odf.office import Annotation, Body, Spreadsheet, Text
from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import Table, TableCell, TableRow
from odf.text import P

from context_chat_backend.chain.ingest.doc_loader import _load_ods, decode_source
from context_chat_backend.types import SourceItem


def _make_ods(rows: list[list[tuple[str, dict]]]) -> BytesIO:
	'''Build a minimal ODS file; each cell is (display text, odf attributes).'''
	doc = OpenDocumentSpreadsheet()
	table = Table(name='Sheet1')
	for row_cells in rows:
		row = TableRow()
		for text, attrs in row_cells:
			cell = TableCell(**attrs)
			cell.addElement(P(text=text))
			row.addElement(cell)
		table.addElement(row)
	doc.spreadsheet.addElement(table)  # pyright: ignore[reportAttributeAccessIssue] - odfpy assigns .spreadsheet dynamically
	out = BytesIO()
	doc.save(out)
	out.seek(0)
	return out


class TestLoadOds:
	def test_extracts_cell_text(self):
		ods = _make_ods([
			[('name', {'valuetype': 'string'}), ('value', {'valuetype': 'string'})],
			[('a', {'valuetype': 'string'}), ('42', {'valuetype': 'float', 'value': 42})],
		])
		result = _load_ods(ods)
		assert 'name' in result
		assert '42' in result

	def test_time_cell_with_timezone_offset_does_not_crash(self):
		'''Regression test: a bare timezone offset exported as a time cell.'''
		ods = _make_ods([
			[('zone', {'valuetype': 'string'}), ('-08:00', {'valuetype': 'time', 'timevalue': '-08:00'})],
		])
		result = _load_ods(ods)
		assert '-08:00' in result
		assert 'zone' in result

	def test_empty_rows_are_skipped(self):
		ods = _make_ods([
			[('data', {'valuetype': 'string'})],
			[('', {'valuetype': 'string'}), ('', {'valuetype': 'string'})],
			[('more', {'valuetype': 'string'})],
		])
		lines = _load_ods(ods).split('\n')
		assert len(lines) == 2

	def test_attribute_only_value_is_indexed(self):
		'''Cells can carry a typed value attribute without rendered text.'''
		ods = _make_ods([
			[('a', {'valuetype': 'string'}), ('', {'valuetype': 'float', 'value': 42})],
		])
		result = _load_ods(ods)
		assert '42' in result

	def test_repeated_cells_and_rows_are_expanded(self):
		doc = OpenDocumentSpreadsheet()
		table = Table(name='Sheet1')
		row = TableRow(numberrowsrepeated=2)
		for _ in range(2):
			cell = TableCell(valuetype='string', numbercolumnsrepeated=2)
			cell.addElement(P(text='a'))
			row.addElement(cell)
		table.addElement(row)
		doc.spreadsheet.addElement(table)  # pyright: ignore[reportAttributeAccessIssue] - odfpy assigns .spreadsheet dynamically
		out = BytesIO()
		doc.save(out)
		out.seek(0)
		assert _load_ods(out).split('\n') == ['a a a a', 'a a a a']

	def test_repeated_blank_cells_do_not_pad(self):
		'''Calc pads populated rows with blank cells repeated up to the 16384-column grid.'''
		ods = _make_ods([
			[('data', {'valuetype': 'string'}), ('', {'valuetype': 'string', 'numbercolumnsrepeated': 16383})],
		])
		result = _load_ods(ods)
		assert result == 'data'

	def test_cell_annotation_is_not_a_value(self):
		doc = OpenDocumentSpreadsheet()
		table = Table(name='Sheet1')
		row = TableRow()
		cell = TableCell(valuetype='string')
		cell.addElement(P(text='value'))
		annotation = Annotation()
		annotation.addElement(P(text='comment text'))
		cell.addElement(annotation)
		row.addElement(cell)
		table.addElement(row)
		doc.spreadsheet.addElement(table)  # pyright: ignore[reportAttributeAccessIssue] - odfpy assigns .spreadsheet dynamically
		out = BytesIO()
		doc.save(out)
		out.seek(0)
		result = _load_ods(out)
		assert 'value' in result
		assert 'comment text' not in result

	def test_tables_outside_the_spreadsheet_are_not_indexed(self):
		'''Print headers and other bodies can carry tables that are not worksheet content.'''
		doc = OpenDocumentSpreadsheet()
		table = Table(name='Sheet1')
		row = TableRow()
		cell = TableCell(valuetype='string')
		cell.addElement(P(text='sheet value'))
		row.addElement(cell)
		table.addElement(row)
		doc.getElementsByType(Spreadsheet)[0].addElement(table)

		stray_text = Text()
		stray_table = Table(name='Stray')
		stray_row = TableRow()
		stray_cell = TableCell(valuetype='string')
		stray_cell.addElement(P(text='print header'))
		stray_row.addElement(stray_cell)
		stray_table.addElement(stray_row)
		stray_text.addElement(stray_table)
		doc.getElementsByType(Body)[0].addElement(stray_text)

		out = BytesIO()
		doc.save(out)
		out.seek(0)
		result = _load_ods(out)
		assert result == 'sheet value'


class TestDecodeSourceOds:
	def _source(self, content: BytesIO) -> SourceItem:
		return SourceItem(
			userIds=['user1'],
			reference='files__default: 123',
			title='sheet.ods',
			modified=0,
			type='application/vnd.oasis.opendocument.spreadsheet',
			provider='files__default',
			size=1.0,
			content=content,
		)

	def test_ods_mimetype_uses_text_loader(self):
		ods = _make_ods([
			[('cell', {'valuetype': 'string'}), ('-08:00', {'valuetype': 'time', 'timevalue': '-08:00'})],
		])
		result = decode_source(self._source(ods))
		assert '-08:00' in result
