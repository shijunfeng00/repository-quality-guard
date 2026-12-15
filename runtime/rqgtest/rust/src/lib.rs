//! Rust implementation of the rqgtest Case contract.
//!
//! Only [`TestCase`] and [`StatefulTestCase`] are user-facing Case contracts.
//! A cargo test is merely a host for invoking the controlled TestUnit functions.

use std::fmt::Debug;
use std::panic::{catch_unwind, AssertUnwindSafe};

/// Independent expected observation, never generated from the entrypoint.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Expected<T> {
    Return(T),
    Error(String),
}

/// Exactly four user-implemented methods; the execution engine is not overridable.
pub trait TestCase {
    type Input;
    type Actual;
    type Expected;
    type Error: Debug;
    type Entrypoint: FnMut(Self::Input) -> Result<Self::Actual, Self::Error>;

    fn get_enterpoint(&self) -> Self::Entrypoint;
    fn get_input_data(&self) -> Vec<Self::Input>;
    fn get_output_data(&self) -> Vec<Expected<Self::Expected>>;
    fn equals(&self, expected: &Self::Expected, actual: &Self::Actual) -> bool;
}

/// One step against the *same* production object for a StatefulTestCase.
pub trait StateStep<Production, Actual, Error> {
    fn apply(&self, production: &mut Production) -> Result<Actual, Error>;
}

/// Exactly four user-implemented methods; `get_enterpoint` constructs one object.
pub trait StatefulTestCase {
    type Production;
    type Step: StateStep<Self::Production, Self::Actual, Self::Error>;
    type Actual;
    type Expected;
    type Error: Debug;

    fn get_enterpoint(&self) -> Self::Production;
    fn get_input_data(&self) -> Vec<Self::Step>;
    fn get_output_data(&self) -> Vec<Expected<Self::Expected>>;
    fn equals(&self, expected: &Self::Expected, actual: &Self::Actual) -> bool;
}

#[derive(Debug, Clone, Copy, Eq, PartialEq)]
pub enum Status { Pass, Fail, Invalid }

#[derive(Debug, Clone, Eq, PartialEq)]
pub struct Sample {
    pub index: usize,
    pub status: Status,
    pub detail: String,
}

#[derive(Debug, Clone, Eq, PartialEq)]
pub struct Batch {
    pub status: Status,
    pub samples: Vec<Sample>,
    pub invalid_reason: Option<String>,
}

impl Batch {
    fn new() -> Self { Self { status: Status::Pass, samples: Vec::new(), invalid_reason: None } }
    fn add(&mut self, status: Status, detail: &str) {
        if status == Status::Invalid { self.status = Status::Invalid; }
        else if status == Status::Fail && self.status == Status::Pass { self.status = Status::Fail; }
        self.samples.push(Sample { index: self.samples.len(), status, detail: detail.to_owned() });
    }
    fn invalid(&mut self, detail: &str) {
        self.status = Status::Invalid;
        self.invalid_reason = Some(detail.to_owned());
    }
}

fn compare<E: Debug, X, A>(
    observation: Result<A, E>,
    expected: &Expected<X>,
    oracle: impl FnOnce(&X, &A) -> bool,
) -> (Status, &'static str) {
    match (observation, expected) {
        (Ok(actual), Expected::Return(want)) => {
            match catch_unwind(AssertUnwindSafe(|| oracle(want, &actual))) {
                Ok(true) => (Status::Pass, "matched"),
                Ok(false) => (Status::Fail, "oracle mismatch"),
                Err(_) => (Status::Invalid, "oracle panicked"),
            }
        }
        (Err(error), Expected::Error(want)) => {
            if format!("{error:?}") == *want { (Status::Pass, "expected error") }
            else { (Status::Fail, "error mismatch") }
        }
        (Ok(_), Expected::Error(_)) => (Status::Fail, "expected error but returned"),
        (Err(_), Expected::Return(_)) => (Status::Fail, "unexpected error"),
    }
}

/// Owned inputs/expected values are paired only after both iterables are materialized.
/// Panics in production, data providers, or Oracle are INVALID, not ordinary FAIL.
pub fn run_case<C: TestCase>(case: &C, max_samples: usize) -> Batch {
    let mut batch = Batch::new();
    let provided = catch_unwind(AssertUnwindSafe(||
        (case.get_input_data(), case.get_output_data(), case.get_enterpoint())
    ));
    let (inputs, expected, mut production) = match provided {
        Ok(v) => v,
        Err(_) => { batch.invalid("case data or entrypoint panicked"); return batch; }
    };
    if inputs.len() != expected.len() { batch.invalid("input/expected length mismatch"); return batch; }
    if inputs.is_empty() { batch.invalid("no observations"); return batch; }
    for (index, (input, want)) in inputs.into_iter().zip(expected.iter()).enumerate() {
        if index >= max_samples { batch.invalid("sample limit reached"); break; }
        let actual = catch_unwind(AssertUnwindSafe(|| production(input)));
        let (status, detail) = match actual {
            Ok(value) => compare(value, want, |e,a| case.equals(e,a)),
            Err(_) => (Status::Invalid, "production panicked"),
        };
        batch.add(status, detail);
    }
    batch
}

/// The production object is built ONCE, retained across steps and dropped on exit.
pub fn run_stateful_case<C: StatefulTestCase>(case: &C, max_samples: usize) -> Batch {
    let mut batch = Batch::new();
    let provided = catch_unwind(AssertUnwindSafe(||
        (case.get_input_data(), case.get_output_data(), case.get_enterpoint())
    ));
    let (steps, expected, mut production) = match provided {
        Ok(v) => v,
        Err(_) => { batch.invalid("stateful data or constructor panicked"); return batch; }
    };
    if steps.len() != expected.len() { batch.invalid("input/expected length mismatch"); return batch; }
    if steps.is_empty() { batch.invalid("no observations"); return batch; }
    for (index, (step, want)) in steps.into_iter().zip(expected.iter()).enumerate() {
        if index >= max_samples { batch.invalid("sample limit reached"); break; }
        let actual = catch_unwind(AssertUnwindSafe(|| step.apply(&mut production)));
        let (status, detail) = match actual {
            Ok(value) => compare(value, want, |e,a| case.equals(e,a)),
            Err(_) => (Status::Invalid, "production panicked"),
        };
        batch.add(status, detail);
    }
    batch
}

/// Register a standard Case as a native libtest entry. A non-Case fails to compile.
/// Native `#[test]` functions cannot enter the rqgtest ledger via this macro.
#[macro_export]
macro_rules! rqgtest_case {
    ($name:ident, $case:expr) => {
        #[test]
        fn $name() {
            let case = $case;
            let report = $crate::run_case(&case, usize::MAX);
            assert_eq!(report.status, $crate::Status::Pass, "rqgtest Case failed: {report:?}");
        }
    };
}

/// Register a StatefulTestCase; its steps run serially against one object.
#[macro_export]
macro_rules! rqgtest_stateful_case {
    ($name:ident, $case:expr) => {
        #[test]
        fn $name() {
            let case = $case;
            let report = $crate::run_stateful_case(&case, usize::MAX);
            assert_eq!(report.status, $crate::Status::Pass, "rqgtest StatefulCase failed: {report:?}");
        }
    };
}

pub mod result_v1;
pub use result_v1::{to_result_v1, ResultError};
