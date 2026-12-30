"""Words a food may not be sold with: they describe treating or preventing an illness."""
import re

MEDICAL = re.compile(
    r"\b(cur(?:e|es|ed|ing)|treat(?:s|ed|ing|ment|ments)?|heal(?:s|ed|ing)|remed(?:y|ies)|revers(?:e|es|ed|ing)|prevent(?:s|ed|ing|ion)?|"
    r"medicines?|diabet\w*|cancer\w*|tumou?rs?|hypertension|high blood pressure|asthma|arthritis|heart disease|kidney stones?|thyroid|pcos|piles|covid\w*)\b", re.I)
