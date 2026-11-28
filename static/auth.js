(() => {
  const tabs = [...document.querySelectorAll("[data-auth-tab]")];
  const forms = [...document.querySelectorAll(".auth-form")];
  const message = document.getElementById("auth-message");

  tabs.forEach((tab) => tab.addEventListener("click", () => {
    tabs.forEach((item) => item.classList.toggle("active", item === tab));
    forms.forEach((form) => form.classList.toggle("active", form.id === `${tab.dataset.authTab}-form`));
    message.textContent = "";
    message.classList.remove("success");
  }));

  async function submit(form, endpoint) {
    const data = Object.fromEntries(new FormData(form).entries());
    message.textContent = "";
    message.classList.remove("success");
    try {
      const response = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Something went wrong.");
      if (endpoint.endsWith("login")) {
        window.location.reload();
        return;
      }
      document.querySelector('[data-auth-tab="login"]').click();
      document.querySelector('#login-form [name="username"]').value = data.username;
      message.textContent = result.message;
      message.classList.add("success");
    } catch (error) {
      message.textContent = error.message || "Couldn't connect. Please try again.";
    }
  }

  document.getElementById("login-form").addEventListener("submit", (event) => {
    event.preventDefault();
    submit(event.currentTarget, "/api/login");
  });
  document.getElementById("register-form").addEventListener("submit", (event) => {
    event.preventDefault();
    submit(event.currentTarget, "/api/register");
  });
})();
