#include "kiarabot/core/runtime/platform/service_config.hpp"

#include <algorithm>
#include <array>
#include <cctype>
#include <charconv>
#include <ctime>
#include <fcntl.h>
#include <memory>
#include <set>
#include <stdexcept>
#include <unistd.h>
#include <vector>

#include <arpa/inet.h>
#include <nlohmann/json.hpp>
#include <openssl/pem.h>
#include <openssl/x509_vfy.h>
#include <openssl/x509v3.h>
#include <sys/stat.h>

#include "kiarabot/core/domain/target/time.hpp"

namespace kiarabot::core::platform {
namespace {

constexpr std::size_t kMaxFileBytes = 1024 * 1024;
struct FileFailure {};
class File {
public:
  explicit File(const std::string& path)
      : descriptor_(open(path.c_str(), O_RDONLY | O_NOFOLLOW | O_NONBLOCK)) {}
  ~File() {
    if (descriptor_ >= 0) {
      close(descriptor_);
    }
  }
  File(const File&) = delete;
  File& operator=(const File&) = delete;
  int get() const {
    return descriptor_;
  }

private:
  int descriptor_;
};
std::string read_file(const std::string& path, bool private_key = false) {
  if (path.empty() || path.find('\0') != std::string::npos) {
    throw FileFailure{};
  }
  const File file(path);
  struct stat status {};
  if (file.get() < 0 || fstat(file.get(), &status) != 0 || !S_ISREG(status.st_mode) ||
      status.st_size <= 0 || static_cast<std::uintmax_t>(status.st_size) > kMaxFileBytes ||
      (private_key && ((status.st_mode & 0077) != 0 || status.st_uid != geteuid()))) {
    throw FileFailure{};
  }
  std::string content;
  std::array<char, 4096> buffer{};
  for (;;) {
    const auto count = read(file.get(), buffer.data(), buffer.size());
    if (count < 0) {
      throw FileFailure{};
    }
    if (count == 0) {
      break;
    }
    content.append(buffer.data(), static_cast<std::size_t>(count));
    if (content.size() > kMaxFileBytes) {
      throw FileFailure{};
    }
  }
  return content;
}
bool address_valid(const std::string& endpoint, bool probe) {
  const auto separator = endpoint.find(':');
  if (separator == std::string::npos) {
    return false;
  }
  const auto host = endpoint.substr(0, separator);
  const auto port = endpoint.substr(separator + 1);
  unsigned int value = 0;
  const auto parsed = std::from_chars(port.data(), port.data() + port.size(), value);
  in_addr address{};
  return !port.empty() && parsed.ec == std::errc{} && parsed.ptr == port.data() + port.size() &&
         value <= 65535 && inet_pton(AF_INET, host.c_str(), &address) == 1 &&
         (!probe || host == "127.0.0.1");
}
bool exact_keys(const nlohmann::json& object, const std::set<std::string>& keys) {
  if (!object.is_object() || object.size() != keys.size()) {
    return false;
  }
  for (const auto& key : keys) {
    if (!object.contains(key)) {
      return false;
    }
  }
  return true;
}
bool bounded_config_string(const nlohmann::json& value, std::size_t maximum);
bool host_absolute_path(const nlohmann::json& value) {
  if (!bounded_config_string(value, 4096)) {
    return false;
  }
  const auto& text = value.get_ref<const std::string&>();
  return text.front() == '/';
}
bool host_name(const nlohmann::json& value, std::size_t maximum) {
  if (!bounded_config_string(value, maximum)) {
    return false;
  }
  for (const unsigned char character : value.get_ref<const std::string&>()) {
    if (!((character >= 'a' && character <= 'z') || (character >= 'A' && character <= 'Z') ||
          (character >= '0' && character <= '9') || character == '-' || character == '_' ||
          character == '.' || character == ':')) {
      return false;
    }
  }
  return true;
}
bool host_string_list(const nlohmann::json& value, std::size_t maximum, std::size_t item_maximum,
                      bool names) {
  if (!value.is_array() || value.size() > maximum) {
    return false;
  }
  for (const auto& item : value) {
    if (names ? !host_name(item, item_maximum) : !bounded_config_string(item, item_maximum)) {
      return false;
    }
  }
  return true;
}
bool host_sha256(const nlohmann::json& value) {
  if (!value.is_string() || value.get_ref<const std::string&>().size() != 64) {
    return false;
  }
  for (const char character : value.get_ref<const std::string&>()) {
    if (!((character >= '0' && character <= '9') || (character >= 'a' && character <= 'f'))) {
      return false;
    }
  }
  return true;
}
bool host_package_shape(const nlohmann::json& value) {
  return exact_keys(value, {"plugin_type_id", "root", "sha256", "launch_profile",
                            "allowed_argument_names"}) &&
         host_name(value["plugin_type_id"], 128) && host_absolute_path(value["root"]) &&
         host_sha256(value["sha256"]) && host_name(value["launch_profile"], 128) &&
         host_string_list(value["allowed_argument_names"], 64, 128, true);
}
bool host_profile_shape(const nlohmann::json& value) {
  return exact_keys(value, {"name", "executable", "fixed_arguments", "allowed_environment_names",
                            "credential_environment"}) &&
         host_name(value["name"], 128) && host_absolute_path(value["executable"]) &&
         host_string_list(value["fixed_arguments"], 64, 1024, false) &&
         host_string_list(value["allowed_environment_names"], 64, 128, true) &&
         (value["credential_environment"].is_string()
              ? host_name(value["credential_environment"], 128)
              : value["credential_environment"].is_null());
}
bool canonical_hex(const nlohmann::json& value) {
  if (!value.is_string()) {
    return false;
  }
  const auto text = value.get<std::string>();
  return text.size() == 64 && std::all_of(text.begin(), text.end(), [](char character) {
           return (character >= '0' && character <= '9') || (character >= 'a' && character <= 'f');
         });
}
bool canonical_uuid_text(const nlohmann::json& value) {
  if (!value.is_string()) {
    return false;
  }
  const auto text = value.get<std::string>();
  if (text.size() != 36) {
    return false;
  }
  for (std::size_t index = 0; index < text.size(); ++index) {
    const char character = text[index];
    if (index == 8 || index == 13 || index == 18 || index == 23) {
      if (character != '-')
        return false;
    } else if (!((character >= '0' && character <= '9') || (character >= 'a' && character <= 'f') ||
                 (character >= 'A' && character <= 'F'))) {
      return false;
    }
  }
  return true;
}
bool runtime_peers_shape(const nlohmann::json& value) {
  if (!value.is_array() || value.size() > 64) {
    return false;
  }
  std::set<std::string> certificates;
  for (const auto& entry : value) {
    std::set<std::string> keys = {"certificate_sha256", "instance_id", "installation_id",
                                  "permissions"};
    if (entry.contains("account_id")) {
      keys.insert("account_id");
    }
    if (!entry.is_object() || !exact_keys(entry, keys) ||
        !canonical_hex(entry["certificate_sha256"]) || !canonical_uuid_text(entry["instance_id"]) ||
        !canonical_uuid_text(entry["installation_id"]) ||
        (entry.contains("account_id") && !canonical_uuid_text(entry["account_id"])) ||
        !entry["permissions"].is_array() || entry["permissions"].empty() ||
        entry["permissions"].size() > 2) {
      return false;
    }
    const auto certificate = entry["certificate_sha256"].get<std::string>();
    if (!certificates.insert(certificate).second) {
      return false;
    }
    std::set<std::string> permissions;
    for (const auto& permission : entry["permissions"]) {
      if (!permission.is_string())
        return false;
      const auto name = permission.get<std::string>();
      if (name != "task.read" && name != "task.schedule")
        return false;
      if (!permissions.insert(name).second)
        return false;
    }
  }
  return true;
}

bool host_peers_shape(const nlohmann::json& value) {
  if (!value.is_array() || value.size() > 64) {
    return false;
  }
  std::set<std::string> host_ids;
  std::set<std::string> certificates;
  for (const auto& entry : value) {
    if (!entry.is_object() || !exact_keys(entry, {"host_id", "certificate_sha256"}) ||
        !entry["host_id"].is_string() || !entry["certificate_sha256"].is_string()) {
      return false;
    }
    const auto host_id = entry["host_id"].get<std::string>();
    const auto certificate = entry["certificate_sha256"].get<std::string>();
    const bool safe_host_id = std::all_of(host_id.begin(), host_id.end(), [](char character) {
      return (character >= 'a' && character <= 'z') || (character >= 'A' && character <= 'Z') ||
             (character >= '0' && character <= '9') || character == '-' || character == '_' ||
             character == '.' || character == ':';
    });
    if (host_id.empty() || host_id.size() > 128 || !safe_host_id || certificate.size() != 64 ||
        !std::all_of(certificate.begin(), certificate.end(),
                     [](char character) {
                       return (character >= '0' && character <= '9') ||
                              (character >= 'a' && character <= 'f');
                     }) ||
        !host_ids.insert(host_id).second || !certificates.insert(certificate).second) {
      return false;
    }
  }
  return true;
}
bool control_runtime_peers_shape(const nlohmann::json& value) {
  if (!value.is_array() || value.size() > 8) {
    return false;
  }
  std::set<std::string> certificates;
  for (const auto& entry : value) {
    if (!entry.is_object() || !exact_keys(entry, {"certificate_sha256"}) ||
        !entry["certificate_sha256"].is_string()) {
      return false;
    }
    const auto& certificate = entry["certificate_sha256"].get_ref<const std::string&>();
    if (certificate.size() != 64 ||
        !std::all_of(certificate.begin(), certificate.end(),
                     [](char character) {
                       return (character >= '0' && character <= '9') ||
                              (character >= 'a' && character <= 'f');
                     }) ||
        !certificates.insert(certificate).second) {
      return false;
    }
  }
  return true;
}
bool host_material_shape(const nlohmann::json& value) {
  if (!exact_keys(value, {"host_id", "sqlite_path", "runtime_endpoint", "credential_directory",
                          "packages", "profiles", "environment"}) ||
      !host_name(value["host_id"], 128) || !host_absolute_path(value["sqlite_path"]) ||
      !host_absolute_path(value["credential_directory"]) ||
      !value["runtime_endpoint"].is_string() ||
      !address_valid(value["runtime_endpoint"].get<std::string>(), false) ||
      !value["packages"].is_array() || value["packages"].empty() || value["packages"].size() > 64 ||
      !value["profiles"].is_array() || value["profiles"].empty() || value["profiles"].size() > 32 ||
      !value["environment"].is_object() || value["environment"].size() > 64) {
    return false;
  }
  for (const auto& package : value["packages"]) {
    if (!host_package_shape(package)) {
      return false;
    }
  }
  for (const auto& profile : value["profiles"]) {
    if (!host_profile_shape(profile)) {
      return false;
    }
  }
  for (const auto& [name, item] : value["environment"].items()) {
    if (!host_name(nlohmann::json(name), 128) || !bounded_config_string(item, 1024)) {
      return false;
    }
  }
  return true;
}
HostMaterial host_material(const nlohmann::json& value) {
  HostMaterial material{value["host_id"].get<std::string>(),
                        value["sqlite_path"].get<std::string>(),
                        value["runtime_endpoint"].get<std::string>(),
                        value["credential_directory"].get<std::string>(),
                        {},
                        {},
                        {}};
  for (const auto& package : value["packages"]) {
    material.packages.push_back(
        {package["plugin_type_id"].get<std::string>(), package["root"].get<std::string>(),
         package["sha256"].get<std::string>(), package["launch_profile"].get<std::string>(),
         package["allowed_argument_names"].get<std::vector<std::string>>()});
  }
  for (const auto& profile : value["profiles"]) {
    HostLaunchProfileMaterial material_profile;
    material_profile.name = profile["name"].get<std::string>();
    material_profile.executable = profile["executable"].get<std::string>();
    material_profile.fixed_arguments = profile["fixed_arguments"].get<std::vector<std::string>>();
    material_profile.allowed_environment_names =
        profile["allowed_environment_names"].get<std::vector<std::string>>();
    material_profile.credential_environment =
        profile["credential_environment"].is_string()
            ? profile["credential_environment"].get<std::string>()
            : std::string{};
    material.profiles.push_back(std::move(material_profile));
  }
  for (const auto& [name, item] : value["environment"].items()) {
    material.environment.emplace_back(name, item.get<std::string>());
  }
  return material;
}
bool database_identifier(const std::string& value) {
  return !value.empty() && value.size() <= 63 &&
         std::all_of(value.begin(), value.end(), [](unsigned char character) {
           return (character >= 'a' && character <= 'z') ||
                  (character >= '0' && character <= '9') || character == '_';
         });
}
bool database_shape(const nlohmann::json& value) {
  if (!exact_keys(value, {"host", "port", "name", "migration_role", "runtime_role", "password_file",
                          "ca_file"}) ||
      !value["port"].is_number_unsigned() || value["port"].get<std::uint64_t>() == 0 ||
      value["port"].get<std::uint64_t>() > 65535) {
    return false;
  }
  for (const auto* key :
       {"host", "name", "migration_role", "runtime_role", "password_file", "ca_file"}) {
    if (!value[key].is_string() || value[key].get_ref<const std::string&>().empty() ||
        value[key].get_ref<const std::string&>().find('\0') != std::string::npos) {
      return false;
    }
  }
  const auto& host = value["host"].get_ref<const std::string&>();
  return host.size() <= 253 && host.front() != '/' &&
         std::none_of(host.begin(), host.end(),
                      [](unsigned char character) {
                        return character == ',' || std::isspace(character) != 0;
                      }) &&
         database_identifier(value["name"].get_ref<const std::string&>()) &&
         database_identifier(value["migration_role"].get_ref<const std::string&>()) &&
         database_identifier(value["runtime_role"].get_ref<const std::string&>()) &&
         value["migration_role"] != value["runtime_role"];
}
bool endpoint_valid(const std::string& endpoint) {
  const auto colon = endpoint.find(':');
  if (colon == std::string::npos || colon == 0 || colon > 253) {
    return false;
  }
  const auto host = endpoint.substr(0, colon);
  const auto port = endpoint.substr(colon + 1);
  unsigned int number = 0;
  const auto parsed = std::from_chars(port.data(), port.data() + port.size(), number);
  return !port.empty() && parsed.ec == std::errc{} && parsed.ptr == port.data() + port.size() &&
         number > 0 && number <= 65535 && host.front() != '.' && host.back() != '.' &&
         std::all_of(host.begin(), host.end(), [](unsigned char c) {
           return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                  c == '-' || c == '.';
         });
}
bool https_origin(const std::string& origin) {
  if (origin.size() > 512 || !origin.starts_with("https://")) {
    return false;
  }
  const auto authority = origin.substr(8);
  if (authority.empty() || std::any_of(authority.begin(), authority.end(), [](unsigned char c) {
        return c <= 32 || c >= 127 || std::string_view{"/\\?#@*"}.find(c) != std::string_view::npos;
      })) {
    return false;
  }
  std::string port;
  if (authority.front() == '[') {
    const auto close = authority.find(']');
    if (close == std::string::npos) {
      return false;
    }
    in6_addr address{};
    if (::inet_pton(AF_INET6, authority.substr(1, close - 1).c_str(), &address) != 1) {
      return false;
    }
    if (close + 1 < authority.size()) {
      if (authority[close + 1] != ':') {
        return false;
      }
      port = authority.substr(close + 2);
      if (port.empty()) {
        return false;
      }
    }
  } else {
    const auto colon = authority.find(':');
    const auto host = authority.substr(0, colon);
    if (!endpoint_valid(host + ":443") ||
        std::any_of(host.begin(), host.end(),
                    [](unsigned char c) { return c >= 'A' && c <= 'Z'; })) {
      return false;
    }
    std::size_t start = 0;
    while (start < host.size()) {
      const auto end = host.find('.', start);
      const auto label = host.substr(start, end == std::string::npos ? end : end - start);
      if (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-') {
        return false;
      }
      if (end == std::string::npos) {
        break;
      }
      start = end + 1;
    }
    if (colon != std::string::npos) {
      port = authority.substr(colon + 1);
      if (port.empty()) {
        return false;
      }
    }
  }
  if (!port.empty()) {
    unsigned number = 0;
    const auto parsed = std::from_chars(port.data(), port.data() + port.size(), number);
    return parsed.ec == std::errc{} && parsed.ptr == port.data() + port.size() && number > 0 &&
           number <= 65535;
  }
  return true;
}
bool control_api_shape(const nlohmann::json& value) {
  if (!value.is_object() || !value.contains("listen") || !value.contains("identity_endpoint") ||
      !value["listen"].is_string() || !value["identity_endpoint"].is_string() ||
      !address_valid(value["listen"].get<std::string>(), false) ||
      !endpoint_valid(value["identity_endpoint"].get<std::string>())) {
    return false;
  }
  // A deployment chooses either the legacy single endpoint or the fixed multi-host registry; an
  // ambiguous combination is rejected so routing never silently prefers one host.
  if (value.contains("host_endpoint") && value.contains("host_endpoints")) {
    return false;
  }
  for (const auto& [key, entry] : value.items()) {
    if (key == "listen" || key == "identity_endpoint") {
      continue;
    }
    if (key == "websocket_origins") {
      if (!entry.is_array() || entry.size() > 32) {
        return false;
      }
      std::set<std::string> unique;
      for (const auto& origin : entry) {
        if (!origin.is_string() || !https_origin(origin.get<std::string>()) ||
            !unique.insert(origin.get<std::string>()).second) {
          return false;
        }
      }
      continue;
    }
    if (key == "host_endpoints") {
      if (!entry.is_object() || entry.empty() || entry.size() > 1024) {
        return false;
      }
      for (const auto& [host_id, endpoint] : entry.items()) {
        if (host_id.empty() || host_id.size() > 128 || host_id.find('\0') != std::string::npos ||
            !endpoint.is_string() || !endpoint_valid(endpoint.get<std::string>())) {
          return false;
        }
      }
      continue;
    }
    if (key == "websocket_allow_missing_origin") {
      if (!entry.is_boolean()) {
        return false;
      }
      continue;
    }
    if (key == "secret_delivery_recipients") {
      if (!entry.is_string()) {
        return false;
      }
      const auto& path = entry.get_ref<const std::string&>();
      if (path.empty() || path.size() > 4096 || path.front() != '/' ||
          path.find('\0') != std::string::npos || path.find('\n') != std::string::npos) {
        return false;
      }
      continue;
    }
    if (key != "runtime_endpoint" && key != "scheduler_endpoint" && key != "model_endpoint" &&
        key != "host_endpoint") {
      return false;
    }
    if (!entry.is_string() || !endpoint_valid(entry.get<std::string>())) {
      return false;
    }
  }
  return true;
}
bool bounded_config_string(const nlohmann::json& value, std::size_t maximum) {
  if (!value.is_string()) {
    return false;
  }
  const auto& text = value.get_ref<const std::string&>();
  return !text.empty() && text.size() <= maximum && text.find('\0') == std::string::npos;
}
bool symmetric_key_file_shape(const nlohmann::json& value) {
  return exact_keys(value, {"id", "file"}) && bounded_config_string(value["id"], 1024) &&
         bounded_config_string(value["file"], 4096);
}
bool positive_integer(const nlohmann::json& value) {
  return value.is_number_integer() && (value.is_number_unsigned() ? value.get<std::uint64_t>() > 0
                                                                  : value.get<std::int64_t>() > 0);
}
bool verification_shape(const nlohmann::json& value) {
  if (!exact_keys(value, {"catalog_id", "version", "key_version", "valid_until_epoch_seconds"}) ||
      !value["catalog_id"].is_string() || !positive_integer(value["version"]) ||
      !positive_integer(value["key_version"]) ||
      !positive_integer(value["valid_until_epoch_seconds"])) {
    return false;
  }
  const auto& id = value["catalog_id"].get_ref<const std::string&>();
  if (id.size() != 36 || id[14] != '4' ||
      (id[19] != '8' && id[19] != '9' && id[19] != 'a' && id[19] != 'b')) {
    return false;
  }
  for (std::size_t index = 0; index < id.size(); ++index) {
    if (index == 8 || index == 13 || index == 18 || index == 23) {
      if (id[index] != '-') {
        return false;
      }
    } else if (!((id[index] >= '0' && id[index] <= '9') ||
                 (id[index] >= 'a' && id[index] <= 'f'))) {
      return false;
    }
  }
  // Largest positive whole epoch second representable by the domain int64-ns UTC.
  return value["valid_until_epoch_seconds"].get<std::uint64_t>() <= 9223372036ULL;
}
bool identity_security_shape(const nlohmann::json& value) {
  if (!exact_keys(value, {"token_key", "request_key", "receipt_key", "delegation_key", "issuer",
                          "clock", "verification"}) ||
      !verification_shape(value["verification"]) || !symmetric_key_file_shape(value["token_key"]) ||
      !symmetric_key_file_shape(value["request_key"]) ||
      !symmetric_key_file_shape(value["receipt_key"]) ||
      !bounded_config_string(value["issuer"], 1024) ||
      !exact_keys(value["delegation_key"], {"id", "public_key_file", "private_key_file"}) ||
      !bounded_config_string(value["delegation_key"]["id"], 1024) ||
      !bounded_config_string(value["delegation_key"]["public_key_file"], 4096) ||
      !bounded_config_string(value["delegation_key"]["private_key_file"], 4096) ||
      !exact_keys(value["clock"], {"trusted", "maximum_known_skew_ms"}) ||
      !value["clock"]["trusted"].is_boolean() || !value["clock"]["trusted"].get<bool>()) {
    return false;
  }
  const auto& skew = value["clock"]["maximum_known_skew_ms"];
  if (!skew.is_number_integer()) {
    return false;
  }
  if (skew.is_number_unsigned()) {
    return skew.get<std::uint64_t>() <= 2000;
  }
  return skew.get<std::int64_t>() >= 0 && skew.get<std::int64_t>() <= 2000;
}
bool model_security_shape(const nlohmann::json& value) {
  if (!exact_keys(value, {"root_key_file", "key_version"}) ||
      !symmetric_key_file_shape(value["root_key_file"])) {
    return false;
  }
  const auto& version = value["key_version"];
  if (version.is_number_unsigned()) {
    return version.get<std::uint64_t>() > 0;
  }
  return version.is_number_integer() && version.get<std::int64_t>() > 0;
}
IdentitySymmetricKeyFile symmetric_key_file(const nlohmann::json& value) {
  return {value["id"].get<std::string>(), value["file"].get<std::string>()};
}
IdentitySecurityMaterial identity_security_material(const nlohmann::json& value) {
  const auto& delegation = value["delegation_key"];
  return {symmetric_key_file(value["token_key"]),
          symmetric_key_file(value["request_key"]),
          symmetric_key_file(value["receipt_key"]),
          {delegation["id"].get<std::string>(), delegation["public_key_file"].get<std::string>(),
           delegation["private_key_file"].get<std::string>()},
          value["issuer"].get<std::string>(),
          {value["clock"]["trusted"].get<bool>(),
           value["clock"]["maximum_known_skew_ms"].get<std::uint32_t>()},
          {value["verification"]["catalog_id"].get<std::string>(),
           value["verification"]["version"].get<std::uint64_t>(),
           value["verification"]["key_version"].get<std::uint64_t>(),
           value["verification"]["valid_until_epoch_seconds"].get<std::int64_t>()}};
}
bool valid_time(X509* certificate, std::time_t validation_time) {
  const std::unique_ptr<ASN1_TIME, decltype(&ASN1_TIME_free)> now(
      ASN1_TIME_set(nullptr, validation_time), ASN1_TIME_free);
  if (!now) {
    return false;
  }
  const auto not_before = ASN1_TIME_compare(X509_get0_notBefore(certificate), now.get());
  return (not_before == -1 || not_before == 0) &&
         ASN1_TIME_compare(X509_get0_notAfter(certificate), now.get()) == 1;
}
int no_password(char*, int, int, void*) {
  return 0;
}
std::optional<target::TimePoint> certificate_time(const ASN1_TIME* encoded) {
  std::tm decoded{};
  if (ASN1_TIME_to_tm(encoded, &decoded) != 1) {
    return std::nullopt;
  }
  const std::chrono::year_month_day date{
      std::chrono::year{decoded.tm_year + 1900},
      std::chrono::month{static_cast<unsigned>(decoded.tm_mon + 1)},
      std::chrono::day{static_cast<unsigned>(decoded.tm_mday)}};
  if (!date.ok() || decoded.tm_hour < 0 || decoded.tm_hour > 23 || decoded.tm_min < 0 ||
      decoded.tm_min > 59 || decoded.tm_sec < 0 || decoded.tm_sec > 59) {
    return std::nullopt;
  }
  const auto seconds = std::chrono::duration_cast<std::chrono::seconds>(
                           std::chrono::sys_days{date}.time_since_epoch()) +
                       std::chrono::hours{decoded.tm_hour} + std::chrono::minutes{decoded.tm_min} +
                       std::chrono::seconds{decoded.tm_sec};
  const auto point = target::time_point_from_parts({seconds.count(), 0});
  if (const auto* value = std::get_if<target::TimePoint>(&point)) {
    return *value;
  }
  return std::nullopt;
}
std::optional<TlsValidity> validate_tls(const TlsMaterial& material, std::time_t validation_time) {
  using Bio = std::unique_ptr<BIO, decltype(&BIO_free)>;
  using Certificate = std::unique_ptr<X509, decltype(&X509_free)>;
  using Key = std::unique_ptr<EVP_PKEY, decltype(&EVP_PKEY_free)>;
  using Store = std::unique_ptr<X509_STORE, decltype(&X509_STORE_free)>;
  using Context = std::unique_ptr<X509_STORE_CTX, decltype(&X509_STORE_CTX_free)>;
  const Bio cert_bio(
      BIO_new_mem_buf(material.certificate.data(), static_cast<int>(material.certificate.size())),
      BIO_free);
  const Bio key_bio(
      BIO_new_mem_buf(material.private_key.data(), static_cast<int>(material.private_key.size())),
      BIO_free);
  const Bio ca_bio(BIO_new_mem_buf(material.ca.data(), static_cast<int>(material.ca.size())),
                   BIO_free);
  if (!cert_bio || !key_bio || !ca_bio) {
    return std::nullopt;
  }
  const Certificate leaf(PEM_read_bio_X509(cert_bio.get(), nullptr, nullptr, nullptr), X509_free);
  const Key key(PEM_read_bio_PrivateKey(key_bio.get(), nullptr, no_password, nullptr),
                EVP_PKEY_free);
  const Store store(X509_STORE_new(), X509_STORE_free);
  if (!leaf || !key || !store || !valid_time(leaf.get(), validation_time) ||
      X509_check_private_key(leaf.get(), key.get()) != 1) {
    return std::nullopt;
  }
  bool has_ca = false;
  for (;;) {
    const Certificate ca(PEM_read_bio_X509(ca_bio.get(), nullptr, nullptr, nullptr), X509_free);
    if (!ca) {
      break;
    }
    if (!valid_time(ca.get(), validation_time) || X509_check_ca(ca.get()) <= 0 ||
        X509_STORE_add_cert(store.get(), ca.get()) != 1) {
      return std::nullopt;
    }
    has_ca = true;
  }
  if (!has_ca) {
    return std::nullopt;
  }
  // Keep chain ownership separate: stack only borrows certificates held by this vector.
  const auto free_stack = [](STACK_OF(X509) * stack) { sk_X509_free(stack); };
  const std::unique_ptr<STACK_OF(X509), decltype(free_stack)> chain(sk_X509_new_null(), free_stack);
  std::vector<Certificate> intermediates;
  if (!chain) {
    return std::nullopt;
  }
  for (;;) {
    Certificate certificate(PEM_read_bio_X509(cert_bio.get(), nullptr, nullptr, nullptr),
                            X509_free);
    if (!certificate) {
      break;
    }
    if (!valid_time(certificate.get(), validation_time) ||
        sk_X509_push(chain.get(), certificate.get()) == 0) {
      return std::nullopt;
    }
    intermediates.push_back(std::move(certificate));
  }
  const Context context(X509_STORE_CTX_new(), X509_STORE_CTX_free);
  if (!context || X509_STORE_CTX_init(context.get(), store.get(), leaf.get(), chain.get()) != 1) {
    return std::nullopt;
  }
  X509_VERIFY_PARAM_set_time(X509_STORE_CTX_get0_param(context.get()), validation_time);
  if (X509_STORE_CTX_set_purpose(context.get(), X509_PURPOSE_SSL_SERVER) != 1 ||
      X509_verify_cert(context.get()) != 1) {
    return std::nullopt;
  }
  // Borrow exactly the chain OpenSSL selected after successful mature verification.
  const auto* verified = X509_STORE_CTX_get0_chain(context.get());
  if (!verified || sk_X509_num(verified) <= 0) {
    return std::nullopt;
  }
  TlsValidity validity{target::TimePoint::min(), target::TimePoint::max()};
  for (int index = 0; index < sk_X509_num(verified); ++index) {
    const auto* certificate = sk_X509_value(verified, index);
    const auto begin = certificate_time(X509_get0_notBefore(certificate));
    const auto end = certificate_time(X509_get0_notAfter(certificate));
    if (!begin || !end || *begin >= *end) {
      return std::nullopt;
    }
    validity.not_before = std::max(validity.not_before, *begin);
    validity.not_after = std::min(validity.not_after, *end);
  }
  if (validity.not_before >= validity.not_after) {
    return std::nullopt;
  }
  return validity;
}

} // namespace

std::string_view service_name(target::Service service) noexcept {
  switch (service) {
  case target::Service::Identity:
    return "identity";
  case target::Service::Runtime:
    return "runtime";
  case target::Service::Host:
    return "plugin-host";
  case target::Service::Scheduler:
    return "scheduler";
  case target::Service::Model:
    return "model";
  case target::Service::Control:
    return "control";
  }
  return "unknown";
}
ConfigResult load_service_config(const std::string& path, target::Service service,
                                 target::TimePoint now) {
  nlohmann::json document;
  try {
    std::vector<std::set<std::string>> object_keys;
    bool duplicate = false;
    const auto callback = [&](int, nlohmann::json::parse_event_t event, nlohmann::json& parsed) {
      if (event == nlohmann::json::parse_event_t::object_start) {
        object_keys.emplace_back();
      }
      if (event == nlohmann::json::parse_event_t::key &&
          !object_keys.back().insert(parsed.get<std::string>()).second) {
        duplicate = true;
      }
      if (event == nlohmann::json::parse_event_t::object_end) {
        object_keys.pop_back();
      }
      return true;
    };
    document = nlohmann::json::parse(read_file(path), callback);
    std::set<std::string> keys{"schema_version", "service", "probe_listen", "tls"};
    if (service != target::Service::Control) {
      keys.insert("grpc_listen");
    }
    if (document.contains("control_api")) {
      if (service != target::Service::Control || !control_api_shape(document["control_api"])) {
        return ConfigFailure{2, "invalid_control_api_config"};
      }
      keys.insert("control_api");
    }
    if (document.contains("model_security")) {
      if (service != target::Service::Model || !model_security_shape(document["model_security"])) {
        return ConfigFailure{2, "invalid_model_security_config"};
      }
      keys.insert("model_security");
    }
    if (document.contains("identity_security")) {
      if (service != target::Service::Identity || !document.contains("database") ||
          !identity_security_shape(document["identity_security"])) {
        return ConfigFailure{2, "invalid_identity_security_config"};
      }
      keys.insert("identity_security");
    }
    if (document.contains("identity_endpoint")) {
      if ((service != target::Service::Runtime && service != target::Service::Scheduler &&
           service != target::Service::Model && service != target::Service::Host) ||
          !document["identity_endpoint"].is_string() ||
          !endpoint_valid(document["identity_endpoint"].get<std::string>())) {
        return ConfigFailure{2, "invalid_identity_endpoint_config"};
      }
      keys.insert("identity_endpoint");
    }
    if (document.contains("model_endpoint")) {
      if (service != target::Service::Runtime || !document["model_endpoint"].is_string() ||
          !endpoint_valid(document["model_endpoint"].get<std::string>())) {
        return ConfigFailure{2, "invalid_model_endpoint_config"};
      }
      keys.insert("model_endpoint");
    }
    if (document.contains("scheduler_endpoint")) {
      if (service != target::Service::Runtime || !document["scheduler_endpoint"].is_string() ||
          !endpoint_valid(document["scheduler_endpoint"].get<std::string>())) {
        return ConfigFailure{2, "invalid_scheduler_endpoint_config"};
      }
      keys.insert("scheduler_endpoint");
    }
    if (document.contains("instance_delegation_sealed_file")) {
      if (service != target::Service::Runtime ||
          !document["instance_delegation_sealed_file"].is_string()) {
        return ConfigFailure{2, "invalid_instance_delegation_sealed_file_config"};
      }
      const auto path = document["instance_delegation_sealed_file"].get<std::string>();
      if (path.empty() || path.size() > 4096) {
        return ConfigFailure{2, "invalid_instance_delegation_sealed_file_config"};
      }
      keys.insert("instance_delegation_sealed_file");
    }
    if (document.contains("model_instance_delegation_sealed_file")) {
      if (service != target::Service::Runtime ||
          !document["model_instance_delegation_sealed_file"].is_string()) {
        return ConfigFailure{2, "invalid_model_instance_delegation_sealed_file_config"};
      }
      const auto path = document["model_instance_delegation_sealed_file"].get<std::string>();
      if (path.empty() || path.size() > 4096) {
        return ConfigFailure{2, "invalid_model_instance_delegation_sealed_file_config"};
      }
      keys.insert("model_instance_delegation_sealed_file");
    }
    if (document.contains("runtime_endpoint")) {
      if (service != target::Service::Scheduler || !document["runtime_endpoint"].is_string() ||
          !endpoint_valid(document["runtime_endpoint"].get<std::string>())) {
        return ConfigFailure{2, "invalid_runtime_endpoint_config"};
      }
      keys.insert("runtime_endpoint");
    }
    if (document.contains("host")) {
      if (service != target::Service::Host || !host_material_shape(document["host"])) {
        return ConfigFailure{2, "invalid_host_config"};
      }
      keys.insert("host");
    }
    if (document.contains("bridge_listen")) {
      if (service != target::Service::Runtime || !document["bridge_listen"].is_string()) {
        return ConfigFailure{2, "invalid_bridge_listen_config"};
      }
      keys.insert("bridge_listen");
    }
    if (document.contains("resource_catalogs")) {
      const auto& catalogs = document["resource_catalogs"];
      const std::set<std::string> families{"accounts", "installations", "instances", "adapters",
                                           "hosts"};
      std::set<std::string> identifiers;
      if (service != target::Service::Runtime || !catalogs.is_object() ||
          catalogs.size() != families.size()) {
        return ConfigFailure{2, "invalid_resource_catalogs"};
      }
      for (const auto& [family, identifier] : catalogs.items()) {
        if (!families.contains(family) || !identifier.is_string()) {
          return ConfigFailure{2, "invalid_resource_catalogs"};
        }
        const auto text = identifier.get<std::string>();
        if (text.size() != 36 || text[14] != '4' ||
            std::string_view("89ab").find(text[19]) == std::string_view::npos ||
            !identifiers.insert(text).second) {
          return ConfigFailure{2, "invalid_resource_catalogs"};
        }
        for (std::size_t i = 0; i < text.size(); ++i) {
          const bool separator = i == 8 || i == 13 || i == 18 || i == 23;
          if (separator
                  ? text[i] != '-'
                  : !((text[i] >= '0' && text[i] <= '9') || (text[i] >= 'a' && text[i] <= 'f'))) {
            return ConfigFailure{2, "invalid_resource_catalogs"};
          }
        }
      }
      keys.insert("resource_catalogs");
    }
    if (document.contains("hosts")) {
      if (service != target::Service::Runtime || !host_peers_shape(document["hosts"])) {
        return ConfigFailure{2, "invalid_hosts_config"};
      }
      keys.insert("hosts");
    }
    if (document.contains("runtime_peers")) {
      if (service != target::Service::Scheduler ||
          !runtime_peers_shape(document["runtime_peers"])) {
        return ConfigFailure{2, "invalid_runtime_peers_config"};
      }
      keys.insert("runtime_peers");
    }
    if (document.contains("control_runtime_peers")) {
      if (service != target::Service::Runtime ||
          !control_runtime_peers_shape(document["control_runtime_peers"])) {
        return ConfigFailure{2, "invalid_control_runtime_peers_config"};
      }
      keys.insert("control_runtime_peers");
    }
    if (document.contains("database")) {
      if (service == target::Service::Control || service == target::Service::Host ||
          !database_shape(document["database"])) {
        return ConfigFailure{2, "invalid_database_config"};
      }
      keys.insert("database");
    }
    if (duplicate || !exact_keys(document, keys) ||
        !document["schema_version"].is_number_integer() || document["schema_version"] != 1 ||
        document["service"] != service_name(service) || !document["probe_listen"].is_string() ||
        !exact_keys(document["tls"], {"certificate_file", "private_key_file", "ca_file"})) {
      return ConfigFailure{2, "invalid_config"};
    }
    ProcessConfig config{
        service, document["probe_listen"].get<std::string>(), {}, {}, std::nullopt};
    if (service != target::Service::Control) {
      config.grpc_listen = document["grpc_listen"].get<std::string>();
    }
    if (!address_valid(config.probe_listen, true) ||
        (service != target::Service::Control && !address_valid(config.grpc_listen, false))) {
      return ConfigFailure{2, "invalid_address"};
    }
    if (document.contains("bridge_listen")) {
      const auto bridge_listen = document["bridge_listen"].get<std::string>();
      // The external Bridge listener must be a distinct bind target and never aliases the owner
      // mTLS or probe sockets. Port 0 selects an ephemeral port, so an equal "host:0" string does
      // not alias: the kernel assigns different ports.
      const bool explicit_port = !bridge_listen.ends_with(":0");
      if (!address_valid(bridge_listen, false) ||
          (explicit_port &&
           (bridge_listen == config.grpc_listen || bridge_listen == config.probe_listen))) {
        return ConfigFailure{2, "invalid_bridge_listen_address"};
      }
      config.bridge_listen = bridge_listen;
    }
    if (document.contains("resource_catalogs")) {
      for (const auto& [family, identifier] : document["resource_catalogs"].items()) {
        config.resource_catalogs.emplace(family, identifier.get<std::string>());
      }
    }
    if (document.contains("hosts")) {
      for (const auto& entry : document["hosts"]) {
        config.hosts.push_back(
            {entry["host_id"].get<std::string>(), entry["certificate_sha256"].get<std::string>()});
      }
    }
    if (document.contains("runtime_peers")) {
      for (const auto& entry : document["runtime_peers"]) {
        SchedulerRuntimePeerMaterial peer{entry["certificate_sha256"].get<std::string>(),
                                          entry["instance_id"].get<std::string>(),
                                          entry["installation_id"].get<std::string>(),
                                          std::nullopt,
                                          {}};
        if (entry.contains("account_id")) {
          peer.account_id = entry["account_id"].get<std::string>();
        }
        for (const auto& permission : entry["permissions"]) {
          peer.permissions.push_back(permission.get<std::string>());
        }
        config.runtime_peers.push_back(std::move(peer));
      }
    }
    if (document.contains("control_runtime_peers")) {
      for (const auto& entry : document["control_runtime_peers"]) {
        config.control_runtime_peers.push_back({entry["certificate_sha256"].get<std::string>()});
      }
    }
    if (document.contains("control_api")) {
      ControlApiMaterial control_material;
      control_material.listen = document["control_api"]["listen"].get<std::string>();
      control_material.identity_endpoint =
          document["control_api"]["identity_endpoint"].get<std::string>();
      for (const auto& [key, field] :
           std::initializer_list<std::pair<const char*, std::optional<std::string>*>>{
               {"runtime_endpoint", &control_material.runtime_endpoint},
               {"scheduler_endpoint", &control_material.scheduler_endpoint},
               {"model_endpoint", &control_material.model_endpoint},
               {"host_endpoint", &control_material.host_endpoint}}) {
        if (document["control_api"].contains(key)) {
          *field = document["control_api"][key].get<std::string>();
        }
      }
      if (document["control_api"].contains("host_endpoints")) {
        for (const auto& [host_id, endpoint] : document["control_api"]["host_endpoints"].items()) {
          control_material.host_endpoints.emplace(host_id, endpoint.get<std::string>());
        }
      }
      if (document["control_api"].contains("websocket_origins")) {
        control_material.websocket_origins =
            document["control_api"]["websocket_origins"].get<std::vector<std::string>>();
      }
      control_material.websocket_allow_missing_origin =
          document["control_api"].value("websocket_allow_missing_origin", false);
      if (document["control_api"].contains("secret_delivery_recipients")) {
        control_material.secret_delivery_recipients =
            document["control_api"]["secret_delivery_recipients"].get<std::string>();
      }
      config.control_api = std::move(control_material);
    }
    if (document.contains("model_security")) {
      if (service != target::Service::Model || !model_security_shape(document["model_security"])) {
        return ConfigFailure{2, "invalid_model_security_config"};
      }
      keys.insert("model_security");
    }
    if (document.contains("model_security")) {
      const auto& material = document["model_security"];
      config.model_security = ModelSecurityMaterial{symmetric_key_file(material["root_key_file"]),
                                                    material["key_version"].get<std::uint64_t>()};
    }
    if (document.contains("identity_security")) {
      config.identity_security = identity_security_material(document["identity_security"]);
    }
    if (document.contains("identity_endpoint")) {
      config.identity_endpoint = document["identity_endpoint"].get<std::string>();
    }
    if (document.contains("model_endpoint")) {
      config.model_endpoint = document["model_endpoint"].get<std::string>();
    }
    if (document.contains("scheduler_endpoint")) {
      config.scheduler_endpoint = document["scheduler_endpoint"].get<std::string>();
    }
    if (document.contains("instance_delegation_sealed_file")) {
      config.instance_delegation_sealed_file =
          document["instance_delegation_sealed_file"].get<std::string>();
    }
    if (document.contains("model_instance_delegation_sealed_file")) {
      config.model_instance_delegation_sealed_file =
          document["model_instance_delegation_sealed_file"].get<std::string>();
    }
    if (document.contains("model_endpoint")) {
      if (service != target::Service::Runtime || !document["model_endpoint"].is_string() ||
          !endpoint_valid(document["model_endpoint"].get<std::string>())) {
        return ConfigFailure{2, "invalid_model_endpoint_config"};
      }
      keys.insert("model_endpoint");
    }
    if (document.contains("runtime_endpoint")) {
      config.runtime_endpoint = document["runtime_endpoint"].get<std::string>();
    }
    if (document.contains("host")) {
      config.host = host_material(document["host"]);
    }
    const auto certificate_path = document["tls"]["certificate_file"].get<std::string>();
    const auto key_path = document["tls"]["private_key_file"].get<std::string>();
    const auto ca_path = document["tls"]["ca_file"].get<std::string>();
    try {
      config.tls = {read_file(certificate_path), read_file(key_path, true), read_file(ca_path)};
      config.tls.validity = validate_tls(
          config.tls, std::chrono::system_clock::to_time_t(
                          std::chrono::time_point_cast<std::chrono::system_clock::duration>(now)));
      if (!config.tls.validity || !tls_valid_at(*config.tls.validity, now)) {
        return ConfigFailure{1, "invalid_tls"};
      }
    } catch (const FileFailure&) {
      return ConfigFailure{1, "tls_file_unavailable"};
    }
    if (document.contains("database")) {
      const auto& database = document["database"];
      try {
        auto password = read_file(database["password_file"].get<std::string>(), true);
        if (password.size() > 4096) {
          return ConfigFailure{2, "invalid_database_password"};
        }
        if (!password.empty() && password.back() == '\n') {
          password.pop_back();
        }
        if (password.empty() || password.find_first_of("\r\n") != std::string::npos ||
            password.find('\0') != std::string::npos) {
          return ConfigFailure{2, "invalid_database_password"};
        }
        const auto ca_file = database["ca_file"].get<std::string>();
        (void)read_file(ca_file);
        config.database = DatabaseMaterial{database["host"].get<std::string>(),
                                           database["port"].get<std::uint16_t>(),
                                           database["name"].get<std::string>(),
                                           database["migration_role"].get<std::string>(),
                                           database["runtime_role"].get<std::string>(),
                                           std::move(password),
                                           ca_file};
      } catch (const FileFailure&) {
        return ConfigFailure{1, "database_file_unavailable"};
      }
    }
    return config;
  } catch (const FileFailure&) {
    return ConfigFailure{2, "config_unavailable"};
  } catch (const nlohmann::json::exception&) {
    return ConfigFailure{2, "invalid_config"};
  }
}

} // namespace kiarabot::core::platform
