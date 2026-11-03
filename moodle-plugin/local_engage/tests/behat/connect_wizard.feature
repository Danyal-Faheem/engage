@local @local_engage
Feature: Connect to Engage wizard
  In order to connect Moodle to Engage without a shell
  As an administrator
  I need a setup page that starts from an Engage invite

  Background:
    Given I log in as "admin"

  Scenario: The wizard is reachable under Server and asks for an invite
    When I navigate to "Server > Connect to Engage" in site administration
    Then I should see "Engage registration invite URL"
    And I should see "Not connected"

  Scenario: An address that is not an Engage invite is refused
    Given I navigate to "Server > Connect to Engage" in site administration
    When I set the field "Engage registration invite URL" to "https://example.com/not-an-invite"
    And I press "Connect"
    Then I should see "That is not a valid Engage registration invite address"
