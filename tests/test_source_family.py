from mnemosyne.source_family import source_alias, source_family


def test_source_alias_known_spellings():
    assert source_alias("gallica_bnf") == "gallica"
    assert source_alias("la_contemporaine") == "la_contemporaine_argonnaute"
    assert source_alias("citroen_heritage") == "terre_blanche"
    assert source_alias("aventure_michelin") == "michelin_heritage"


def test_source_family_strips_only_profile_suffixes():
    assert source_family("gallica_presse_articles") == "gallica_presse"
    assert source_family("gallica_presse_fascicules") == "gallica_presse"
    assert source_family("gallica_presse_images_items") == "gallica_presse"
    assert source_family("gallica_presse") == "gallica_presse"
    assert source_family("wikimedia_commons_photos") == "wikimedia_commons"
    assert source_family("la_contemporaine") == "la_contemporaine_argonnaute"
    assert source_family("science_museum_group") == "science_museum_group"
    assert source_family("") == ""
