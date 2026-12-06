from ltl_prep import credentials as C


class FakeVault:
    def __init__(self):
        self.data = {}

    def get_password(self, service, user):
        return self.data.get((service, user))

    def set_password(self, service, user, pw):
        self.data[(service, user)] = pw

    def delete_password(self, service, user):
        del self.data[(service, user)]


def test_no_os_vault_on_this_platform_means_memory_only():
    s = C.KeyStore()            # このテスト環境（Linux）では資格情報マネージャーがない
    assert not s.can_persist
    assert s.set("anthropic", "k1") is False
    assert s.get("anthropic") == "k1"
    s.clear_memory()
    assert s.get("anthropic") == ""


def test_vault_persists_storable_providers():
    v = FakeVault()
    s = C.KeyStore(vault=v)
    assert s.set("openai", " k2 ") is True
    assert v.data[(C.SERVICE, "openai")] == "k2"
    assert C.KeyStore(vault=v).get("openai") == "k2"     # 次回起動でも読める


def test_bedrock_and_ollama_never_persisted():
    v = FakeVault()
    s = C.KeyStore(vault=v)
    assert s.set("bedrock", "bedrock-api-key-xxx") is False
    assert v.data == {}
    assert s.get("bedrock") == "bedrock-api-key-xxx"     # 起動中だけ使える


def test_remember_false_keeps_in_memory_only():
    v = FakeVault()
    s = C.KeyStore(vault=v)
    assert s.set("google", "k3", remember=False) is False
    assert v.data == {} and s.get("google") == "k3"


def test_delete_removes_everywhere_and_tolerates_missing():
    v = FakeVault()
    s = C.KeyStore(vault=v)
    s.set("anthropic", "k4")
    s.delete("anthropic")
    assert s.get("anthropic") == "" and v.data == {}
    s.delete("anthropic")   # 無くてもエラーにしない


def test_is_saved_does_not_return_value():
    from ltl_prep.credentials import KeyStore

    class FakeVault:
        def __init__(self):
            self.d = {}

        def get_password(self, s, u):
            return self.d.get((s, u))

        def set_password(self, s, u, p):
            self.d[(s, u)] = p

        def delete_password(self, s, u):
            self.d.pop((s, u), None)
    ks = KeyStore(vault=FakeVault())
    assert ks.is_saved("anthropic") is False
    ks.set("anthropic", "sk-x")
    assert ks.is_saved("anthropic") is True
    ks.set("openai", "k", remember=False)
    assert ks.is_saved("openai") is False
    assert ks.is_saved("bedrock") is False
    ks.delete("anthropic")
    assert ks.is_saved("anthropic") is False
    assert KeyStore(use_os_vault=False).is_saved("anthropic") is False
