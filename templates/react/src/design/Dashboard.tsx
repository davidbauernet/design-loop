export function Dashboard() {
  return (
    <main id="main" className="dashboard page" tabIndex={-1} data-screen="dashboard">
      <div className="dashboard-intro">
        <p className="eyebrow month">September overview</p>
        <h1 data-geometry="heading">Your money, in view.</h1>
        <p>Track your spending and plan your everyday budget.</p>
      </div>

      <section className="budget-card" aria-labelledby="budget-heading" data-geometry="budget">
        <div className="budget-main">
          <h2 id="budget-heading">Budget summary</h2>
          <p className="budget-total">$1,240<span>.00</span></p>
          <p className="budget-caption">Left to spend this month</p>
          <div className="budget-bar" role="img" aria-label="59 percent of the monthly budget spent">
            <span />
          </div>
          <div className="budget-figures">
            <span>$1,760 spent</span>
            <span>$3,000 planned</span>
          </div>
        </div>
        <div className="budget-breakdown">
          <h3>Spending so far</h3>
          <dl>
            <div><dt>Home &amp; bills</dt><dd>$1,250</dd></div>
            <div><dt>Groceries</dt><dd>$340</dd></div>
            <div><dt>Everything else</dt><dd>$170</dd></div>
          </dl>
        </div>
      </section>
      <p className="dashboard-note">September 1–30</p>
    </main>
  );
}
