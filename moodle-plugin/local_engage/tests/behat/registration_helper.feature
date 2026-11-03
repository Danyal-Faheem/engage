@local @local_engage
Feature: Engage registration helper
  In order to connect Moodle to Engage without copying keys or URLs by hand
  As an administrator
  I need a page that hands an Engage invite to Moodle's own LTI registration

  Background:
    Given I log in as "admin"

  Scenario: The registration helper is reachable from the plugin settings
    When I navigate to "Plugins > Local plugins > Register Moodle with Engage" in site administration
    Then I should see "Engage registration invite URL"
    And I should see "After registration"

  Scenario: An address that is not an Engage invite is refused
    Given I navigate to "Plugins > Local plugins > Register Moodle with Engage" in site administration
    When I set the field "Engage registration invite URL" to "https://example.com/not-an-invite"
    And I press "Start registration"
    Then I should see "That is not a valid Engage registration invite address"
