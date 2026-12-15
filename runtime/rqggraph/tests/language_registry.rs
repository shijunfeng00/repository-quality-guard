use brokk_bifrost_analysis::analyzer::Language;
use rqg_graph::{language_support, store_language_supports};

#[test]
fn all_twelve_language_analyzers_are_registered() {
    for language in Language::ANALYZABLE.iter().copied() {
        assert!(
            language_support(language).is_some(),
            "missing analyzer registration for {language:?}"
        );
    }
}

#[test]
fn store_supports_cover_the_same_language_set() {
    assert!(store_language_supports().iter().all(Option::is_some));
}
