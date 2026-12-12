"""
Generate four independently designed synthetic certificate PDFs for local OCR tests.

The script uses only invented values and visibly marks every page as synthetic.
It does not create or reproduce official government certificate documents.
"""

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


FIXTURE_DIR = Path(__file__).resolve().parent
FONT_PATH = Path("C:/Windows/Fonts/arial.ttf")
BOLD_FONT_PATH = Path("C:/Windows/Fonts/arialbd.ttf")


def font(size, bold=False):
    path = BOLD_FONT_PATH if bold else FONT_PATH
    if path.exists():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def draw_page(lines, title, footer=True):
    image = Image.new("RGB", (1240, 1754), "white")
    draw = ImageDraw.Draw(image)
    y = 75
    draw.text((70, y), title, fill="black", font=font(38, bold=True))
    y += 65
    draw.text(
        (70, y),
        "SYNTHETIC TEST DOCUMENT - NOT OFFICIAL",
        fill="#9c2f2f",
        font=font(25, bold=True),
    )
    y += 70
    for line in lines:
        if isinstance(line, tuple):
            text, bold = line
        else:
            text, bold = line, False
        draw.text((85, y), text, fill="black", font=font(27, bold=bold))
        y += 48
    if footer:
        draw.text(
            (70, 1680),
            "WILLCHAIN SYNTHETIC FIXTURE - NO REAL PERSONAL DATA",
            fill="#555555",
            font=font(20),
        )
    return image


def save_pdf(layout_id, pages):
    pdf_path = FIXTURE_DIR / f"extended_layout_{layout_id}.pdf"
    pages[0].save(
        str(pdf_path),
        "PDF",
        resolution=150,
        save_all=True,
        append_images=pages[1:],
    )
    return pdf_path


LAYOUTS = {
    "A": {
        "description": "Two-column reading order with relocated inline fields.",
        "pages": [
            draw_page(
                [
                    ("Synthetic Register Entry - Layout A", True),
                    ("REGISTRY TOKEN: AX-2026-0001", False),
                    ("", False),
                    ("Full name: Amina Synthetic Boreh", True),
                    ("Birth date: 21 June 1982", False),
                    ("Death date: 03 November 2026", False),
                    ("Sex: FEMALE", False),
                    ("Age at passing: 44", False),
                    ("Place of passing: Lungi", False),
                    ("", False),
                    ("Entry serial: 640127", False),
                    ("Entry recorded: 18th November 2026", False),
                ],
                "LAYOUT A | INDEPENDENT SYNTHETIC DESIGN",
            ),
            draw_page(
                [
                    ("Issue authority: Civil Registry Test Office - Northern District", True),
                    ("Certificate issued: 19 November 2026", False),
                    ("Name of certifier: Synthetic Registrar Q", False),
                    ("Cross-reference: AX-2026-0001", False),
                ],
                "LAYOUT A | SECOND PAGE",
            ),
        ],
        "ground_truth": {
            "deceased_name": "Amina Synthetic Boreh",
            "deceased_first_name": "Amina",
            "deceased_middle_name": "Synthetic",
            "deceased_last_name": "Boreh",
            "date_of_birth": "21 June 1982",
            "date_of_death": "03 November 2026",
            "gender": "FEMALE",
            "age_at_death": "44",
            "place_of_death": "Lungi",
            "place_of_death_components": {
                "country_state": "Sierra Leone",
                "region": "Northern Province",
                "district": "Bombali",
                "city": "Lungi",
            },
            "entry_number": "640127",
            "entry_date": "18 November 2026",
            "certificate_reference_number": "AX-2026-0001",
            "issue_date": "19 November 2026",
            "issuing_authority": "Civil Registry Test Office - Northern District",
        },
        "omitted": [],
        "ambiguous": [],
    },
    "B": {
        "description": "Alternative naming conventions and compact single-column labels.",
        "pages": [
            draw_page(
                [
                    ("CIVIL RECORD TEST CARD", True),
                    ("Deceased person: Brima Synthetic Conteh", True),
                    ("Born on: 12/05/1975", False),
                    ("Passed on: 7 November, 2026", False),
                    ("Recorded gender: MALE", False),
                    ("Age at passing: approximately 51", False),
                    ("Usual city at demise: Makeni", False),
                    ("Registry reference: SERIAL 771903", False),
                    ("Official seal: TEST ONLY", False),
                ],
                "LAYOUT B | ALTERNATIVE LABELS",
            ),
        ],
        "ground_truth": {
            "deceased_name": "Brima Synthetic Conteh",
            "deceased_first_name": "Brima",
            "deceased_middle_name": "Synthetic",
            "deceased_last_name": "Conteh",
            "date_of_birth": "12 May 1975",
            "date_of_death": "07 November 2026",
            "gender": "MALE",
            "age_at_death": "51",
            "place_of_death": "Makeni",
            "certificate_reference_number": "771903",
            "issuing_authority": None,
        },
        "omitted": ["entry_number", "entry_date", "issue_date", "issuing_authority"],
        "ambiguous": ["age_at_death"],
    },
    "C": {
        "description": "Sectioned geography and authority placement in a split two-page layout.",
        "pages": [
            draw_page(
                [
                    ("DEATH RECORD SYNTHETIC SHEET", True),
                    ("Family name: Kallon", True),
                    ("Given name: Mariama", False),
                    ("Additional name: Test", False),
                    ("Date born: 3 Mar 1967", False),
                    ("Date deceased: 25-11-2026", False),
                    ("Gender marker: F", False),
                    ("Completed age: 59", False),
                    ("Place of death", True),
                    ("Country: Sierra Leone", False),
                    ("Province: Eastern Province", False),
                    ("District: Kenema", False),
                    ("City: Kenema", False),
                ],
                "LAYOUT C | MULTI-PAGE GEOGRAPHY",
            ),
            draw_page(
                [
                    ("Issuing authority: Office of Vital Records - Kenema Civil Registry", True),
                    ("Issued at: Kenema", False),
                    ("Issue date: 28 Nov 2026", False),
                    ("Document reference: C-442208", False),
                ],
                "LAYOUT C | SECOND PAGE",
            ),
        ],
        "ground_truth": {
            "deceased_name": "Mariama Test Kallon",
            "deceased_first_name": "Mariama",
            "deceased_middle_name": "Test",
            "deceased_last_name": "Kallon",
            "date_of_birth": "03 March 1967",
            "date_of_death": "25 November 2026",
            "gender": "FEMALE",
            "age_at_death": "59",
            "place_of_death": "Kenema",
            "place_of_death_components": {
                "country_state": "Sierra Leone",
                "region": "Eastern Province",
                "district": "Kenema",
                "city": "Kenema",
            },
            "issue_date": "28 November 2026",
            "issuing_authority": "Office of Vital Records - Kenema Civil Registry",
            "certificate_reference_number": "C-442208",
        },
        "omitted": ["entry_number", "entry_date"],
        "ambiguous": [],
    },
    "D": {
        "description": "Missing fields, ambiguous text, and alternate certificate numbering.",
        "pages": [
            draw_page(
                [
                    ("TEST DEATH NOTICE", True),
                    ("First name: Hassan", False),
                    ("Middle name: Synthetic", False),
                    ("Surname: Turay", False),
                    ("Birth year only: 1991", False),
                    ("Died: 30 November 2026", False),
                    ("Reported sex: Not clearly specified", False),
                    ("Age: approximately 35", False),
                    ("Place of death: Bo Town", False),
                    ("Document reference: 009934", False),
                    ("Issuing authority: (uncompleted)", False),
                ],
                "LAYOUT D | INCOMPLETE SYNTHETIC RECORD",
            ),
        ],
        "ground_truth": {
            "deceased_name": "Hassan Synthetic Turay",
            "deceased_first_name": "Hassan",
            "deceased_middle_name": "Synthetic",
            "deceased_last_name": "Turay",
            "date_of_birth": None,
            "date_of_death": "30 November 2026",
            "gender": None,
            "age_at_death": "35",
            "place_of_death": "Bo Town",
            "certificate_reference_number": "009934",
            "issuing_authority": None,
        },
        "omitted": ["date_of_birth", "gender", "entry_number", "entry_date", "issue_date"],
        "ambiguous": ["age_at_death", "date_of_birth", "gender", "issuing_authority"],
    },
}


def main():
    inventory = {}
    for layout_id, spec in LAYOUTS.items():
        pdf_path = save_pdf(layout_id, spec["pages"])
        ground_truth = dict(spec["ground_truth"])
        record = {
            "layout_id": layout_id,
            "description": spec["description"],
            "pdf": pdf_path.name,
            "pages": len(spec["pages"]),
            "synthetic_marking": "SYNTHETIC TEST DOCUMENT - NOT OFFICIAL",
            "ground_truth": ground_truth,
            "omitted": spec["omitted"],
            "ambiguous": spec["ambiguous"],
        }
        (FIXTURE_DIR / f"extended_layout_{layout_id}.ground_truth.json").write_text(
            json.dumps(record, indent=2),
            encoding="utf-8",
        )
        inventory[layout_id] = record
    (FIXTURE_DIR / "extended_layout_inventory.json").write_text(
        json.dumps(inventory, indent=2),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
