#
# SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#

from io import BytesIO

from odf import teletype
from odf.namespaces import OFFICENS
from odf.office import Spreadsheet
from odf.opendocument import load as load_odf
from odf.table import Table, TableCell, TableRow


def _ods_cell_text(cell) -> str:
	# office:annotation children carry the cell's comment, not its value
	text = ' '.join(
		t
		for node in cell.childNodes
		if getattr(node, 'qname', None) != (OFFICENS, 'annotation')
		for t in (teletype.extractText(node),)
		if t
	).strip()
	if text:
		return text

	# cells that carry their content only in a typed value attribute
	for attr in ('stringvalue', 'value', 'datevalue', 'timevalue', 'booleanvalue'):
		value = cell.getAttribute(attr)
		if value is not None:
			return str(value)
	return ''


def _load_ods(file: BytesIO) -> str:
	# the pandas ODF reader casts time/duration cells through pd.Timestamp, which
	# fails on non-date values like a bare timezone ("-08:00", Google exports);
	# extracting the rendered cell text keeps one bad cell from failing the file
	doc = load_odf(file)
	lines = []
	# scope to office:spreadsheet: page styles and other bodies can carry
	# tables (e.g. print headers) that are not worksheet content
	for spreadsheet in doc.getElementsByType(Spreadsheet):
		for table in spreadsheet.getElementsByType(Table):
			for row in table.getElementsByType(TableRow):
				# repeated cells and rows must be emitted as many times as they
				# appear, or later values end up under the wrong headers; blank
				# repeats contribute nothing once joined (Calc pads rows up to
				# the 16384-column grid) and are skipped to bound memory
				cells = []
				for cell in row.getElementsByType(TableCell):
					text = _ods_cell_text(cell)
					if text:
						cells.extend([text] * int(cell.getAttribute('numbercolumnsrepeated') or 1))
				line = ' '.join(cells)
				if line.strip():
					lines.extend([line] * int(row.getAttribute('numberrowsrepeated') or 1))
	return '\n'.join(lines)
