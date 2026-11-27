use std::cell::RefCell;
use std::time::Duration;

thread_local! {
    static CLIENT: RefCell<Option<awc::Client>> = RefCell::new(None);
}

pub fn get_or_create_client() -> awc::Client {
    CLIENT.with(|c| {
        let mut opt = c.borrow_mut();
        if opt.is_none() {
            *opt = Some(
                awc::Client::builder()
                    .timeout(Duration::from_secs(1200))
                    .connector(
                        awc::Connector::new()
                            .timeout(Duration::from_secs(15))
                            .conn_lifetime(Duration::from_secs(1200))
                            .conn_keep_alive(Duration::from_secs(5))
                            .limit(512),
                    )
                    .finish(),
            );
        }
        opt.as_ref().unwrap().clone()
    })
}
